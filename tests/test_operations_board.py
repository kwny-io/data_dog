"""策略、运行看板和预警的仿真回归。"""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from data_dog.alerting.policy import ReportPolicyGate
from data_dog.alerting.saas import SaaSTestAdapter
from data_dog.schemas.events import CandidateEvent, EvidenceSummary
from data_dog.service.alerting import notify_alert, report_alert
from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope


@pytest.fixture()
def db(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'board.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    monkeypatch.setenv("DD_FORECAST_THRESHOLDS", "temperature:95")
    monkeypatch.setenv("DD_FORECAST_MIN_SAMPLES", "6")
    reset_engine()
    init_db(url)
    yield
    reset_engine()


def candidate(cid, second, side="left"):
    stamp = f"2026-10-01T00:00:{second:02d}Z"
    return CandidateEvent(cid, "sim", f"joint_motor.front_{side}_hip", "temperature_high",
                          "warning", stamp, stamp, 1, evidence_refs=[f"metricwin://{cid}"],
                          evidence=[EvidenceSummary("temperature", 70, 86)])


def process(cand, disposition="inconclusive"):
    with session_scope(tenant_id="local") as s:
        return report_alert(s, tenant_id="local", cand=cand, adapter=SaaSTestAdapter(),
                            report={"investigation_id": "inv_" + cand.candidate_id,
                                    "disposition": disposition, "confidence": 0.95})


def test_missing_support_never_confirms(db):
    c = candidate("now", 16)
    assert not process(replace(c, evidence_refs=[]), "confirmed")["reported"]
    assert not process(replace(c, evidence=[]), "confirmed")["reported"]
    assert not process(replace(c, evidence_refs=["metricwin://other"]), "confirmed")["reported"]
    assert not ReportPolicyGate().evaluate(
        {"disposition": "confirmed", "confidence": 1, "counter_evidence_refs": ["x"]}).report


def test_window_limits_to_evidence_and_one_reference(db):
    cand = candidate("x", 16).to_dict()
    with session_scope(tenant_id="local") as s:
        rows = [{"event_id": str(i), "device_sn": "sim", "component_ref": cand["component_ref"],
                 "occurred_at": f"2026-10-01T00:00:{i:02d}Z", "metrics": {"temperature": i}}
                for i in range(30)]
        rows.append(dict(rows[16], component_ref="neighbor", event_id="sibling"))
        repo.save_telemetry(s, rows, tenant_id="local")
        repo.save_telemetry(s, rows, tenant_id="other")
        data = repo.investigation_window(s, tenant_id="local", candidate=cand)
        assert [r["metrics"]["temperature"] for r in data] == [15, 16, 16]
        assert {r["component_ref"] for r in data} == {cand["component_ref"], "neighbor"}
        assert not repo.investigation_window(s, tenant_id="local", candidate=candidate("y", 40).to_dict())


def test_review_state_and_no_oncall(db, monkeypatch):
    monkeypatch.setenv("DD_NOTIFY_ENABLED", "1")
    r = process(candidate("review", 16), "needs_human_review")
    assert r["event_state"] == "detected"
    dispatch = notify_alert("local", r["event_id"])
    assert dispatch["reason"] == "no_oncall" and not dispatch["dispatched"]


@pytest.mark.parametrize("other,reason", [
    (candidate("prev", 10), "条件②"),
    (candidate("sibling", 14, "right"), "条件④"),
    (candidate("gap", 1), None),
    (candidate("future", 20, "right"), None),
    (replace(candidate("bad", 10), evidence=[]), None),
    (replace(candidate("device", 10), device_sn="other"), None),
])
def test_context_requires_supported_prior_windows(db, other, reason):
    with session_scope(tenant_id="local") as s:
        repo.save_candidates(s, [other], tenant_id="local")
        repo.save_candidates(s, [candidate("foreign", 15, "right")], tenant_id="other")
    result = process(candidate("now", 16))
    assert result["reported"] == bool(reason)
    if reason:
        assert any(reason in r for r in result["decision"]["reasons"])


def test_forecast_separates_joints_tenants_and_duplicate_timestamps(db):
    from data_dog.service.app import create_app
    with TestClient(create_app()) as client:
        with session_scope(tenant_id="local") as s:
            rows = [
                {"event_id": f"{part}{i}", "device_sn": "sim", "component_ref": part,
                 "metrics": {"temperature": value}, "occurred_at": f"2026-10-01T00:{i:02d}:00Z"}
                for i in range(10) for part, value in
                [("left", 70 + i), ("right", 55), ("over", 96)]]
            rows += [dict(rows[0], component_ref="short", event_id=f"dup{i}") for i in range(8)]
            repo.save_telemetry(s, rows, tenant_id="local")
        url = "/v1/forecast/overview"
        assert client.get(url, headers={"X-Tenant-Id": "other"}).json()["items"] == []
        body = client.get(url, headers={"X-Tenant-Id": "local"}).json()
        parts = {r["component_ref"]: r for r in body["items"]}
        assert parts["left"]["status"] == "warning"
        assert parts["left"]["eta_hours"] == pytest.approx(16 / 60)
        assert parts["right"]["status"] == "no_eta"
        assert parts["over"]["status"] == "exceeded"
        assert parts["short"]["status"] == "insufficient"
        assert parts["short"]["n_samples"] == 1

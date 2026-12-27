"""Interval coverage regressions using a private SQLite database and an in-process API."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service.routes.fleet_evaluation import _iso, router
from data_dog.storage.db import Base, get_engine, session_scope
from data_dog.storage.models import (
    CandidateRow,
    FleetDevice,
    FleetLabel,
    InvestigationRunLogRow,
    ReportRow,
    TelemetryEventRow,
)

TENANT = "pilot"
DEVICE = "fleet.simulation.A"
PART = "joint_motor.front_left_hip"
START = 1_700_000_000
PATH = f"/v1/fleet/devices/{DEVICE}/evaluation"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'evaluation.db').as_posix()}")
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    models = (FleetDevice, FleetLabel, TelemetryEventRow, CandidateRow, ReportRow,
              InvestigationRunLogRow)
    Base.metadata.create_all(get_engine(), tables=[m.__table__ for m in models])
    with session_scope(tenant_id=TENANT) as s:
        s.add(FleetDevice(tenant_id=TENANT, device_id=DEVICE, serial="A",
                          source="simulation", channel="file"))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers={"X-Tenant-Id": TENANT}) as client:
        yield client


def _interval(s, index, kind, *, samples=True, matches=False, reports=(), part=PART):
    start = START + index * 10
    s.add(FleetLabel(tenant_id=TENANT, device_id=DEVICE, component=part, label_id=str(index),
                     started=start, ended=start + 10, kind=kind,
                     details={"fault_at": start + 8} if kind == "fault" else {}))
    if samples:
        s.add(TelemetryEventRow(tenant_id=TENANT, device_sn=DEVICE, component_ref=part,
                                event_id=str(index), created_day=start // 86400,
                                occurred_at=_iso(start)))
    for i, decision in enumerate(reports):
        cid = f"c{index}-{i}"
        s.add(CandidateRow(tenant_id=TENANT, device_sn=DEVICE, component_ref=part,
                           candidate_id=cid, signal="temperature", window_start=_iso(start + i),
                           window_end=_iso(start + i + 1), rule_matches=["hot"] if matches else []))
        if decision:
            s.add(ReportRow(tenant_id=TENANT, investigation_id="inv_" + cid,
                            disposition=decision, candidate_refs=[cid]))


@pytest.mark.parametrize("label", [False, True])
def test_no_telemetry_has_no_scores_or_coverage(api, label):
    if label:
        with session_scope(tenant_id=TENANT) as s:
            _interval(s, 0, "fault", samples=False, matches=True, reports=("confirmed",))
            # Telemetry on the right boundary belongs to the next interval.
            s.add(TelemetryEventRow(tenant_id=TENANT, device_sn=DEVICE, component_ref=PART,
                                    event_id="end", created_day=START // 86400,
                                    occurred_at=_iso(START + 10)))
    result = api.get(PATH, params={"export": True}).json()
    summary = result["sample_summary"]
    assert result["total"] == summary["fault_labels"] == int(label)
    assert result["paired"] == 0
    for mode in ("rule", "ai"):
        assert summary[mode] == {
            "with_samples": 0, "no_samples": int(label), "decided": 0, "undecided": 0,
            "sampled_faults": 0, "decided_faults": 0, "decision_coverage": None,
        }
    for scope in ("rule", "paired_rule", "paired_ai"):
        assert all(result[scope][key] is None for key in ("precision", "recall", "f1", "lead_s"))


def test_paged_and_exported_summary_separates_abstentions_from_misses(api):
    with session_scope(tenant_id=TENANT) as s:
        _interval(s, 0, "fault", samples=False)
        _interval(s, 1, "fault")
        _interval(s, 2, "normal", matches=True, reports=(None,))
        _interval(s, 3, "fault", reports=("needs_human_review",))
        _interval(s, 4, "normal", reports=("rejected", None))
        _interval(s, 5, "fault", matches=True, reports=("rejected", "confirmed"))
        _interval(s, 6, "normal", matches=True, reports=("rejected", "rejected"))
        _interval(s, 7, "withdrawn")
        _interval(s, 8, "fault", part="joint_motor.front_right_hip")
    page = api.get(PATH, params={"component": PART, "offset": 2, "limit": 1}).json()
    report = api.get(PATH, params={"component": PART, "export": True}).json()
    assert report["schema"] == "fleet-evaluation-v1" and report["source"] == "simulation"
    assert page["total"] == len(report["items"]) == 7
    assert page["items"] == report["items"][2:3]
    assert page["sample_summary"] == report["sample_summary"] == {
        "fault_labels": 4,
        "rule": {"with_samples": 6, "no_samples": 1, "decided": 6, "undecided": 0,
                 "sampled_faults": 3, "decided_faults": 3, "decision_coverage": 1},
        "ai": {"with_samples": 6, "no_samples": 1, "decided": 2, "undecided": 4,
               "sampled_faults": 3, "decided_faults": 1, "decision_coverage": 2 / 6},
        "ai_undecided": {"no_candidate": 1, "no_report": 1, "unresolved": 2},
    }
    assert report["rule"]["fn"] == 2 and report["rule"]["fp"] == 2
    assert report["rule"]["recall"] == 1 / 3 and report["rule"]["lead_s"] == 8
    assert report["paired"] == 2 and report["paired_rule"]["fp"] == 1
    assert report["paired_ai"]["tn"] == 1 and report["paired_ai"]["tp"] == 1
    assert report["paired_ai"]["lead_s"] == 7
    assert api.get(PATH).json()["total"] == 8


def test_no_candidate_is_a_rule_miss_and_zero_ai_coverage(api):
    with session_scope(tenant_id=TENANT) as s:
        _interval(s, 0, "fault")
    report = api.get(PATH).json()
    assert report["rule"]["recall"] == 0 and report["rule"]["precision"] is None
    assert report["sample_summary"]["ai"]["decision_coverage"] == 0
    assert report["paired_ai"]["recall"] is None and report["paired_ai"]["fn"] == 0


def test_only_normal_intervals_and_unpriced_runs(api):
    with session_scope(tenant_id=TENANT) as s:
        _interval(s, 0, "normal", reports=("rejected",))
        s.add(InvestigationRunLogRow(
            tenant_id=TENANT, run_id="r", candidate_id="c0-0", status="succeeded",
            usage={"cost_usd": 0, "cost_estimated": True, "total_tokens": 10,
                   "prompt_tokens": 8, "completion_tokens": 2},
        ))
    report = api.get(PATH).json()
    assert report["sample_summary"]["ai"]["decided_faults"] == 0
    assert report["paired_ai"]["tn"] == 1
    assert report["paired_ai"]["recall"] is None and report["paired_ai"]["f1"] is None
    assert report["runs"]["successes"] == 1 and report["runs"]["priced"] == 0
    assert report["runs"]["mean_usd"] is None
    estimate = api.get(PATH, params={"input_usd": 1, "output_usd": 2, "export": True}).json()
    assert estimate["runs"]["mean_usd"] == pytest.approx(0.000012)
    assert estimate["sample_summary"] == report["sample_summary"]
    with session_scope(tenant_id=TENANT) as s:
        run = s.get(InvestigationRunLogRow, (TENANT, "r"))
        run.usage = {**run.usage, "cost_estimated": False}
    recorded = api.get(PATH).json()["runs"]
    assert recorded["priced"] == 1 and recorded["mean_usd"] == 0

"""Acceptance metrics from synthetic, explicitly labelled simulation intervals only."""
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

TENANT = "metrics-test"
A, B = "fleet.simulation.A", "fleet.simulation.B"
LEFT, RIGHT = "joint_motor.front_left_hip", "joint_motor.front_right_hip"
START = 1_700_000_000


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'phase2.db').as_posix()}")
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    models = (FleetDevice, FleetLabel, TelemetryEventRow, CandidateRow, ReportRow,
              InvestigationRunLogRow)
    Base.metadata.create_all(get_engine(), tables=[m.__table__ for m in models])
    with session_scope(tenant_id=TENANT) as s:
        for device in (A, B):
            s.add(FleetDevice(tenant_id=TENANT, device_id=device, serial=device[-1],
                              source="simulation", channel="file"))
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers={"X-Tenant-Id": TENANT}) as client:
        yield client


def _get(api, device=A, **params):
    response = api.get(f"/v1/fleet/devices/{device}/evaluation", params=params)
    assert response.is_success, response.text
    return response.json()


def _label(s, name, start, end, *, kind="normal", device=A, part=LEFT, samples=True,
           matched=False, decisions=(), fault_offset=None):
    begin = START + start
    details = {} if fault_offset is None else {"fault_at": begin + fault_offset}
    s.add(FleetLabel(tenant_id=TENANT, device_id=device, label_id=name, component=part,
                     started=begin, ended=START + end, kind=kind, details=details))
    if samples:
        s.add(TelemetryEventRow(tenant_id=TENANT, device_sn=device, component_ref=part,
                                event_id=name, created_day=begin // 86400, occurred_at=_iso(begin),
                                operating_condition="walk" if device == A else "idle"))
    for index, decision in enumerate(decisions):
        cid = f"{name}-{index}"
        at = begin + 10 + index
        s.add(CandidateRow(tenant_id=TENANT, candidate_id=cid, device_sn=device,
                           component_ref=part, signal="temperature", window_start=_iso(at),
                           window_end=_iso(at + 1), rule_matches=["hot"] if matched else []))
        if decision:
            s.add(ReportRow(tenant_id=TENANT, investigation_id="inv_" + cid,
                            disposition=decision, candidate_refs=[cid]))


def test_per_device_false_positives_use_union_of_decided_normal_labels(api):
    with session_scope(tenant_id=TENANT) as s:
        _label(s, "one", 0, 7200, matched=True, decisions=("confirmed", "confirmed"))
        _label(s, "nested", 600, 1200, part=RIGHT)
        _label(s, "overlap", 3600, 10800, part=RIGHT, matched=True, decisions=("rejected",))
        _label(s, "adjacent", 7200, 14400)
        _label(s, "gap", 18000, 21600, part=RIGHT, decisions=("needs_human_review",))
        _label(s, "no-data", 23000, 24000, samples=False, matched=True, decisions=("confirmed",))
        _label(s, "removed", 24000, 25000, kind="withdrawn")
        _label(s, "device-b", 0, 86400, device=B, decisions=("rejected",))

    report = _get(api, export=True)
    page = _get(api, offset=2, limit=1)
    assert report["schema"] == "fleet-evaluation-v1" and report["source"] == "simulation"
    assert "not uptime" in report["fp_frequency_basis"]
    assert page["total"] == len(report["items"]) == 6
    assert page["items"] == report["items"][2:3]
    rule, paired, ai = report["rule"], report["paired_rule"], report["paired_ai"]
    assert rule == page["rule"] and ai == page["paired_ai"]
    assert rule["decided_normals"] == 5 and rule["fp"] == 2
    assert rule["false_positive_rate"] == 2 / 5
    assert rule["normal_label_union_s"] == 18000
    assert rule["fp_per_24h_normal_label"] == pytest.approx(9.6)
    assert paired["normal_label_union_s"] == ai["normal_label_union_s"] == 10800
    assert paired["decided_normals"] == ai["decided_normals"] == report["paired"] == 2
    assert paired["false_positive_rate"] == 1 and paired["fp_per_24h_normal_label"] == 16
    assert ai["false_positive_rate"] == 0.5 and ai["fp_per_24h_normal_label"] == 8
    assert rule["false_negative_rate"] is None and ai["false_negative_rate"] is None
    rows = {r["label_id"]: r for r in report["items"]}
    assert rows["one"]["candidates"] == 2
    assert rows["one"]["rule_outcome"] == rows["one"]["ai_outcome"] == "fp"
    assert rows["overlap"]["rule_outcome"] == "fp" and rows["overlap"]["ai_outcome"] == "tn"
    assert rows["gap"]["rule_outcome"] == "tn" and rows["gap"]["ai_outcome"] is None
    assert rows["no-data"]["rule_outcome"] is rows["no-data"]["ai_outcome"] is None
    assert _get(api, component=LEFT)["rule"]["normal_label_union_s"] == 14400
    other = _get(api, B)
    assert other["total"] == 1 and other["paired_ai"]["normal_label_union_s"] == 86400
    assert other["rule"]["false_positive_rate"] == other["paired_ai"]["fp_per_24h_normal_label"] == 0


def test_fault_misses_exclude_unresolved_and_do_not_supply_normal_hours(api):
    with session_scope(tenant_id=TENANT) as s:
        _label(s, "hit", 0, 60, kind="fault", matched=True, decisions=("rejected",))
        _label(s, "rule-miss", 60, 120, kind="fault", decisions=("confirmed",))
        _label(s, "no-report", 120, 180, kind="fault", decisions=(None,))
        _label(s, "no-sample", 180, 240, kind="fault", samples=False)
    report = _get(api)
    rule, paired, ai = report["rule"], report["paired_rule"], report["paired_ai"]
    assert rule["decided_faults"] == 3 and rule["fn"] == 2
    assert rule["false_negative_rate"] == 2 / 3
    assert paired["decided_faults"] == ai["decided_faults"] == 2
    assert paired["false_negative_rate"] == ai["false_negative_rate"] == 0.5
    rows = {r["label_id"]: r for r in report["items"]}
    assert rows["hit"]["rule_outcome"] == "tp" and rows["hit"]["ai_outcome"] == "fn"
    assert rows["rule-miss"]["rule_outcome"] == "fn" and rows["rule-miss"]["ai_outcome"] == "tp"
    assert rows["no-report"]["ai_outcome"] is None and rows["no-report"]["rule_outcome"] == "fn"
    for scope in (rule, paired, ai):
        assert scope["decided_normals"] == scope["normal_label_union_s"] == 0
        assert scope["false_positive_rate"] is None and scope["fp_per_24h_normal_label"] is None
    assert report["runs"]["mean_usd"] is None


def test_no_decisions_do_not_imply_zero_error(api):
    with session_scope(tenant_id=TENANT) as s:
        _label(s, "pending", 0, 3600, matched=True, decisions=("needs_human_review",))
    pending = _get(api)
    assert pending["rule"]["false_positive_rate"] == 1
    assert pending["paired"] == 0
    for report in (pending, _get(api, B)):
        for scope in ("paired_ai", "paired_rule"):
            scores = report[scope]
            assert scores["false_positive_rate"] is scores["false_negative_rate"] is None
            assert scores["normal_label_union_s"] == 0
            assert scores["fp_per_24h_normal_label"] is None


def test_lead_quartiles_require_four_hits_with_fault_timestamps(api):
    with session_scope(tenant_id=TENANT) as s:
        for i, offset in enumerate((5, 10, 15, 20, None)):
            _label(s, f"fault-{i}", i * 60, (i + 1) * 60, kind="fault", matched=True,
                   decisions=("confirmed" if i != 3 else "needs_human_review",),
                   fault_offset=offset)
    report = _get(api)
    rule, ai = report["rule"], report["paired_ai"]
    assert rule["tp"] == 5 and rule["timed_hits"] == 4
    assert rule["lead_s"] == 2.5 and rule["lead_p25_s"] == -1.25 and rule["lead_p75_s"] == 6.25
    assert ai["timed_hits"] == 3 and ai["lead_s"] == 0
    assert ai["lead_p25_s"] is ai["lead_p75_s"] is None

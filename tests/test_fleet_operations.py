"""Fleet operations use only the selected tenant and a single observed batch."""
import time

import pytest
from fastapi.testclient import TestClient

from data_dog.service.app import create_app
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import (
    AuditLogRow,
    FleetDevice,
    FleetMinute,
    FleetNode,
    FleetWarning,
    TelemetryEventRow,
)

ROOT = "/v1/fleet/operations"
PREVIEW = ROOT + "/retention/preview"
PURGE = ROOT + "/retention/purge"
POLICY = {"source": "simulation", "keep_days": 30, "batch_size": 2}
OPS = {"X-Ops-Token": "test-ops", "X-Confirm-Tenant": "alpha"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'ops.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    monkeypatch.setenv("DD_OPS_TOKEN", "test-ops")
    reset_engine()
    init_db(url)
    now = int(time.time())
    for tenant in ("alpha", "beta"):
        with session_scope(tenant_id=tenant) as s:
            for source in ("simulation", "live"):
                device = "fleet." + source + ".A"
                s.add(FleetDevice(tenant_id=tenant, device_id=device, source=source,
                                  serial="A", channel="file", owner="new", enabled=1,
                                  lease_until=now + (180 if source == "simulation" else -60)))
                for minute in (60, 120, 180, now // 60 * 60):
                    s.add(FleetMinute(tenant_id=tenant, device_id=device, minute=minute,
                                      samples=7, crossings=3))
                s.add(FleetWarning(tenant_id=tenant, device_id=device, warning_id=source,
                                   component="joint", signal="current", level="urgent",
                                   state="active", started=now, updated=now, details={},
                                   acknowledged=now if source == "live" else 0))
            s.add(TelemetryEventRow(tenant_id=tenant, event_id="one", created_day=0,
                                    device_sn="A", occurred_at="1970-01-01T00:01:00Z",
                                    component_ref="joint"))
            for node, age, backlog in (("old", 300, 99), ("new", 0, 5), ("down", 120, 3)):
                s.add(FleetNode(tenant_id=tenant, node_id=node, heartbeat=now-age, details={
                    "mirror": {"enabled": True, "state": "failed", "last_success": now - 90,
                               "bytes": 4096, "interval_s": 60, "failures": 1, "path": "internal detail"},
                    "spool_id": "q2" if node == "down" else "q1", "backlog": backlog,
                    "collector_image": "registry:5000/dd:r2", "collector_version": "1.2.3",
                    "handoff": {"from": "archive-a", "state": "copying", "copied": 32,
                                "skipped": 2, "path": "internal detail"},
                    "spool_used_bytes": 90, "spool_limit_bytes": 100, "quarantined": 1,
                    "errors": {"A": "internal detail"}, "oldest_pending": now - 400,
                }))
    try:
        with TestClient(create_app(), headers={"X-Tenant-Id": "alpha"}) as client:
            yield client
    finally:
        reset_engine()


def test_scheduled_cleanup_previews_and_limits_each_run(api, capsys):
    from data_dog.fleet_retention import main

    args = ["--tenant", "alpha", "--source", "simulation", "--keep-days", "30",
            "--batch-size", "2", "--max-batches", "1"]
    assert main(args) == 0
    assert '"eligible": 3' in capsys.readouterr().out
    for invalid in (["--apply"], ["--apply", "--confirm", "alpha:live:30:2:1"],
                    ["--apply", "--confirm", "alpha:simulation:1:2:1"]):
        with pytest.raises(SystemExit):
            main(args + invalid)
    _batch(api)
    apply = args + ["--apply", "--confirm", "alpha:simulation:30:2:1"]
    assert main(apply) == 0
    assert api.post(PREVIEW, json=POLICY).json()["first"] == 180
    assert main(apply) == main(apply) == 0
    with session_scope(tenant_id="alpha") as s:
        q = s.query(FleetMinute).filter_by(tenant_id="alpha")
        assert q.filter_by(device_id="fleet.simulation.A").count() == 1
        assert q.filter_by(device_id="fleet.live.A").count() == 4
        assert s.query(TelemetryEventRow).filter_by(tenant_id="alpha").count() == 1
        assert s.query(FleetWarning).filter_by(tenant_id="alpha").count() == 2
        assert s.query(AuditLogRow).filter_by(
            tenant_id="alpha", action="fleet.minutes.scheduled").count() == 2
    with session_scope(tenant_id="beta") as s:
        assert s.query(FleetMinute).filter_by(tenant_id="beta").count() == 8


def test_scheduled_cleanup_audit_failure_rolls_back(api, monkeypatch):
    from data_dog import fleet_retention

    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(fleet_retention.repository, "save_audit", fail)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        fleet_retention.run("alpha", fleet_retention.Policy(**POLICY), max_batches=2, apply=True)
    _batch(api)


def _batch(api):
    response = api.post(PREVIEW, json=POLICY)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["eligible"] == 3 and data["count"] == 2
    assert data["first"] == 60 and data["last"] == 120
    return {**POLICY, "snapshot": data["snapshot"], "issued": data["issued"],
            "confirm": "PURGE simulation 2"}


def test_queue_latest_per_spool_and_current_leases(api):
    result = api.get(ROOT + "/queues")
    assert result.status_code == 200 and "internal detail" not in result.text
    data = result.json()
    assert data["tenant"] == "alpha"
    assert data["backlog"] == 8 and data["quarantined"] == 2
    assert data["active"] == 2 and data["unassigned"] == 1
    assert data["unacknowledged"] == 1
    nodes = {row["id"]: row for row in data["nodes"]}
    assert set(nodes) == {"new", "down"}
    assert nodes["new"]["online"] and nodes["new"]["urgent"] == 1
    assert nodes["new"]["unacknowledged"] == 1
    assert nodes["new"]["collector_image"] == "registry:5000/dd:r2"
    assert nodes["new"]["mirror"]["bytes"] == 4096
    assert "队列备份失败" in nodes["new"]["alerts"]
    assert nodes["new"]["collector_version"] == "1.2.3"
    assert nodes["new"]["handoff"] == {"from": "archive-a", "state": "copying",
                                      "copied": 32, "skipped": 2}
    assert not nodes["down"]["online"] and nodes["down"]["active"] == 0
    assert nodes["new"]["alerts"] and nodes["down"]["alerts"]


def test_grouped_watches_do_not_raise_queue_unread_counts(api):
    with session_scope(tenant_id="alpha") as s:
        s.add(FleetWarning(tenant_id="alpha", device_id="fleet.simulation.A", warning_id="repeat",
                           component="joint", signal="torque", level="watch", state="active",
                           started=1, updated=1, details={"grouped": True}))
    data = api.get(ROOT + "/queues").json()
    assert data["active"] == 3 and data["unacknowledged"] == 1


def test_retention_is_bounded_and_single_use(api):
    batch = _batch(api)
    response = api.post(PURGE, headers=OPS, json=batch)
    assert response.status_code == 200 and response.json()["deleted"] == 2
    assert api.post(PURGE, headers=OPS, json=batch).status_code == 409
    for tenant in ("alpha", "beta"):
        with session_scope(tenant_id=tenant) as s:
            minutes = s.query(FleetMinute).filter_by(tenant_id=tenant)
            sim = minutes.filter_by(device_id="fleet.simulation.A")
            assert sim.count() == (2 if tenant == "alpha" else 4)
            assert sim.filter_by(minute=180).count() == 1
            assert minutes.filter_by(device_id="fleet.live.A").count() == 4
            assert s.query(FleetWarning).filter_by(tenant_id=tenant).count() == 2
            assert s.query(TelemetryEventRow).filter_by(tenant_id=tenant).count() == 1


def test_retention_requires_operator_matching_tenant_and_unchanged_snapshot(api):
    batch = _batch(api)
    assert api.post(PURGE, json=batch).status_code == 401
    assert api.post(PURGE, headers={"X-Ops-Token": "test-ops"}, json=batch).status_code == 400
    wrong = {**OPS, "X-Tenant-Id": "beta", "X-Confirm-Tenant": "beta"}
    assert api.post(PURGE, headers=wrong, json=batch).status_code == 409
    assert api.post(PURGE, headers=OPS, json=dict(batch, confirm="")).status_code == 400
    assert api.post(PURGE, headers=OPS, json=dict(batch, issued=batch["issued"]-310)).status_code == 409
    assert api.post(PURGE, headers=OPS, json=dict(batch, source="live")).status_code == 409
    with session_scope(tenant_id="alpha") as s:
        s.get(FleetMinute, ("alpha", "fleet.simulation.A", 120)).samples += 1
    assert api.post(PURGE, headers=OPS, json=batch).status_code == 409
    _batch(api)


@pytest.mark.parametrize("change", [{"batch_size": 201}, {"keep_days": 0}, {"source": "all"}])
def test_invalid_policy_rejected(api, change):
    assert api.post(PREVIEW, json={**POLICY, **change}).status_code == 422

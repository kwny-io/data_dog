"""The trial threshold is read-only and uses independently labelled healthy windows."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from data_dog.service.app import create_app
from data_dog.storage.db import reset_engine, session_scope
from data_dog.storage.migrations import upgrade_head
from data_dog.storage.models import FleetDevice, FleetLabel, TelemetryEventRow

DEVICE = "fleet.simulation.BASELINE"
PATH = f"/v1/fleet/devices/{DEVICE}"
PART = "joint_motor.front_left_hip"
BASE = 1_700_000_010
LIMITS = {"temperature": 90, "current": 5}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'adaptive.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    upgrade_head(url)
    try:
        with session_scope(tenant_id="local") as s:
            s.add(FleetDevice(tenant_id="local", device_id=DEVICE, source="simulation",
                              serial="BASELINE", channel="file", enabled=1, config=LIMITS, revision=2))
        with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as client:
            yield client
    finally:
        reset_engine()


def label(s, start, end, kind="normal", component=PART):
    s.add(FleetLabel(tenant_id="local", device_id=DEVICE, component=component, kind=kind,
                     label_id=uuid4().hex, started=BASE + start*30, ended=BASE + end*30,
                     details={"source": "simulation"}))


def reading(s, i, *, condition="sim_walk", revision=2, temp=50, amps=-4.5, offset=0):
    stamp = BASE + 30*i + offset
    s.add(TelemetryEventRow(
        tenant_id="local", device_sn=DEVICE, event_id=f"{i}-{offset}-{condition}-{revision}",
        created_day=stamp // 86400, component_ref=PART, operating_condition=condition,
        occurred_at=datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="microseconds"),
        metrics={"_fleet_revision": revision, "temperature": temp, "current": amps, "torque": -2}))


def rows(api, condition="sim_walk"):
    response = api.get(PATH + "/prognostics", params={"condition": condition, "component": PART})
    assert response.status_code == 200, response.text
    return {r["signal"]: r for r in response.json()["result"]["adaptive"]}


def test_normal_only_robust_cap_per_signal_and_read_only(api):
    with session_scope(tenant_id="local") as s:
        label(s, 0, 14)
        label(s, 14, 20, "fault")
        label(s, 20, 25, "withdrawn")
        for i in range(30):
            reading(s, i, temp=85 if i >= 14 else 50)
            reading(s, i, temp=75, condition="sim_load", offset=2)
            reading(s, i, temp=80, revision=1, offset=3)
        reading(s, 4, amps=-5, offset=10)  # one breach invalidates the entire reference window
    signals = rows(api)
    t = signals["temperature"]
    assert t["windows"] == t["samples"] == 13
    assert t["baseline"] == 50 and t["suggested"] == 53 and t["status"] == "suggested"
    assert signals["current"]["baseline"] == 4.5 and signals["current"]["suggested"] == 5
    assert signals["current"]["status"] == "capped"
    assert signals["torque"]["baseline"] == 2 and signals["torque"]["suggested"] is None
    assert signals["torque"]["status"] == "unconfigured"
    assert rows(api, "sim_load")["temperature"]["baseline"] == 75
    with session_scope(tenant_id="local") as s:
        assert s.get(FleetDevice, ("local", DEVICE)).config == LIMITS
        s.query(FleetLabel).filter_by(tenant_id="local", kind="normal").one().kind = "withdrawn"
    assert rows(api)["temperature"]["suggested"] is None


def test_requires_labels_condition_and_disjoint_recent_data(api):
    with session_scope(tenant_id="local") as s:
        label(s, 0, 13, component="joint_motor.rear_left_hip")
        for i in range(13):
            reading(s, i, temp=80 if i >= 10 else 50)
            reading(s, i, condition="unknown")
    assert rows(api)["temperature"]["windows"] == 0
    with session_scope(tenant_id="local") as s:
        label(s, 0, 13)
    t = rows(api)["temperature"]
    assert t["windows"] == 10 and t["suggested"] == 53
    assert rows(api, "unknown")["temperature"]["status"] == "unknown_condition"
    install = api.post(PATH + "/cycles", json={"component": PART, "serial": "R1",
                                               "hours": 2, "at": BASE+30})
    assert install.is_success, install.text
    short = rows(api)["temperature"]
    assert short["windows"] == 9 and short["suggested"] is None
    assert short["status"] == "insufficient"

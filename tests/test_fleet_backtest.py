"""Retrospective forecasts must use only records available at each historical cutoff."""
import pytest
from fastapi.testclient import TestClient

from data_dog.service.app import create_app
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, PartCycle

PATH = "/v1/fleet/devices/fleet.simulation.A/prognostics/backtest"
HIP = "joint_motor.front_left_hip"
KNEE = "joint_motor.front_left_knee"
THIGH = "joint_motor.front_left_thigh"
BASE = 1_700_000_000
PROFILE = {"part_model": "M1", "load_class": "medium"}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'backtest.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    init_db(url)
    try:
        with session_scope(tenant_id="local") as s:
            s.add(FleetDevice(tenant_id="local", device_id="fleet.simulation.A", serial="A",
                              channel="http", source="simulation"))
        with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as client:
            yield client
    finally:
        reset_engine()


def event(hours, offset, action="failure", *, delay=0, profile=PROFILE):
    return {"action": action, "hours": hours, "at": BASE + offset,
            "recorded": BASE + offset + delay, **profile}


def cycle(key, history, *, unit="B", serial="", component=HIP,
          tenant="local", source="simulation"):
    device = f"fleet.{source}.{unit}"
    last = history[-1]
    active = last["action"] in ("install", "reading")
    with session_scope(tenant_id=tenant) as s:
        if not s.get(FleetDevice, (tenant, device)):
            s.add(FleetDevice(tenant_id=tenant, device_id=device, serial=unit, channel="http",
                              source=source))
        s.add(PartCycle(tenant_id=tenant, cycle_id=key, device_id=device, serial=serial or key,
                        component=component, installed=BASE - 100, hours=last["hours"],
                        ended=None if active else last["at"], updated=last["recorded"],
                        outcome="active" if active else last["action"],
                        details={**PROFILE, "history": history}))


def view(api, **params):
    response = api.get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_forecast_uses_first_known_snapshot_and_only_prior_peer_facts(api):
    cycle("target", [event(5, 10, "reading"), event(12, 14, "reading"), event(26, 25)], unit="A")
    for age in [10, 20, 30]:
        cycle(str(age), [event(age, 1)])
    cycle("retired", [event(40, 2, "retired")])
    # A later failure, load edit and new reading must not rewrite this censored observation.
    cycle("late", [event(50, 1, "reading"), event(55, 8, delay=6, profile={**PROFILE, "load_class": "heavy"})])
    cycle("same-time", [event(60, 10)])
    cycle("backdated", [event(60, 3, delay=10)])
    cycle("future", [event(60, 14)])
    cycle("same-serial", [event(60, 1)], serial="target")
    cycle("another-tenant", [event(60, 2)], tenant="tenant-2")
    cycle("another-source", [event(60, 2)], source="live")
    cycle("wrong-model", [event(60, 2, profile={**PROFILE, "part_model": "M2"})])
    cycle("wrong-load", [event(60, 2, profile={**PROFILE, "load_class": "light"})])
    cycle("unknown", [event(60, 2, profile={})])
    result = view(api)
    assert result["scored"] == result["total"] == 1
    assert result["mae_h"] == result["rmse_h"] == result["bias_h"] == 4
    row = result["items"][0]
    assert row["cutoff"] == BASE + 10 and row["age_h"] == 5
    assert row["actual_h"] == 21 and row["predicted_h"] == 25
    assert row["eligible"] == 5 and row["eligible_failures"] == 3
    assert api.get(PATH, headers={"X-Tenant-Id": "other"}).status_code == 404


def test_no_snapshot_no_leakage_from_terminal_metadata_and_unknown_knee(api):
    cycle("post", [event(1, 2, "reading", delay=20), event(50, 15, delay=10)], unit="A")
    cycle("none", [event(50, 15)], unit="A")
    cycle("knee", [event(2, 3, "reading"), event(50, 15)], unit="A", component=KNEE)
    cycle("legacy", [event(1, 1, "install", profile={}), event(50, 15)], unit="A")
    cycle("preventive", [event(10, 15, "preventive")], unit="A")
    data = view(api)
    assert data["total"] == 4 and data["scored"] == 0
    assert data["mae_h"] is None and data["rmse_h"] is None and data["bias_h"] is None
    assert {r["cycle_id"]: r["status"] for r in data["items"]} == {
        "post": "no_snapshot", "none": "no_snapshot", "knee": "incomplete", "legacy": "incomplete",
    }
    assert view(api, component=HIP)["total"] == 3


def test_canonical_axis_and_insufficient_support(api):
    legacy = dict(PROFILE, axis_convention="legacy")
    cycle("A", [event(0, 2, "install", profile=legacy), event(35, 15)], unit="A", component=KNEE)
    for i in range(4):
        cycle(str(i), [event(10 + i, 1)], component=THIGH)
    cycle("ambiguous", [event(5, 1)], component=KNEE)
    cycle("other-axis", [event(5, 1, profile=dict(PROFILE, axis_convention="standard"))], component=KNEE)
    row = view(api)["items"][0]
    assert row["status"] == "insufficient" and row["eligible"] == 4
    assert row["predicted_h"] is None and row["actual_h"] == 35


def test_empty_history_is_not_zero_error(api):
    data = view(api)
    assert data["items"] == [] and data["total"] == 0 and data["mae_h"] is None

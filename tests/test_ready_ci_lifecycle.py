"""Asset revisions, part replacement transactions and repair evidence in isolated SQLite."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.fleet.operations import Profile, register
from data_dog.service.routes.fleet_lifecycle import router
from data_dog.storage.db import init_db, session_scope
from data_dog.storage.models import WorkOrderRow

DEVICE = "fleet.simulation.A"
ROOT = "/v1/fleet"
ASSET = f"{ROOT}/devices/{DEVICE}/asset"
CYCLES = f"{ROOT}/devices/{DEVICE}/cycles"
PART = "joint_motor.front_left_knee"
INSTALL = {"component": PART, "serial": "motor1", "hours": 2, "at": 100,
           "part_model": "M1", "load_class": "heavy", "axis_convention": "standard"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "parts.sqlite").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    init_db(url)
    app = FastAPI()
    app.include_router(router)
    for tenant in ("alpha", "beta"):
        with session_scope(tenant_id=tenant) as s:
            for source, serial in (("simulation", "A"), ("simulation", "B"), ("live", "A")):
                register(s, tenant, Profile(serial=serial, source=source, channel="file"))
    with TestClient(app, headers={"X-Tenant-Id": "alpha"}) as client:
        yield client


def test_asset_update_retains_hours_and_scopes_inventory(api):
    data = {"group_name": "line_1", "owner": "alice", "revision": 0, "hours": 25}
    assert api.post(ASSET, json=data).json()["asset"]["revision"] == 1
    assert api.post(ASSET, json=data).status_code == 409
    data.update(revision=1, hours=23)
    assert api.post(ASSET, json=data).status_code == 422
    del data["hours"]
    saved = api.post(ASSET, json={**data, "owner": "bob"}).json()["asset"]
    assert (saved["hours"], saved["revision"], saved["owner"]) == (25, 2, "bob")

    assets = ROOT + "/assets"
    query = {"source": "simulation", "group": "line_1"}
    page = api.get(assets, params=query).json()
    assert page["groups"] == [{"name": "", "count": 1}, {"name": "line_1", "count": 1}]
    assert page["total"] == 1 and page["items"][0]["asset"] == saved
    assert api.get(assets, params={"search": "%"}).json()["total"] == 0
    assert api.get(assets, params={**query, "ungrouped": True}).json()["total"] == 1
    other = api.get(assets, params=query, headers={"X-Tenant-Id": "beta"}).json()
    assert other["total"] == 0 and other["groups"] == [{"name": "", "count": 2}]


def test_replacement_conflict_rolls_back_then_installs_a_fresh_cycle(api):
    old = api.post(CYCLES, json=INSTALL).json()["cycle"]
    path = CYCLES + "/" + old["id"]
    occupied = {**INSTALL, "component": "joint_motor.rear_left_knee", "serial": "occupied"}
    assert api.post(CYCLES, json=occupied).status_code == 200
    update = {"action": "preventive", "revision": 1, "at": 120, "hours": 12, "note": "wear",
              "replacement": "occupied", "replacement_part_model": "M2",
              "replacement_load_class": "light"}
    assert api.post(path, json=update).status_code == 409
    # Creating the new part failed after the old row had been flushed.
    page = api.get(CYCLES).json()
    assert page["total"] == 0 and old in page["active"]
    update["replacement"] = "motor2"
    result = api.post(path, json=update).json()
    ended, active = result["cycle"], result["replacement"]
    assert ended["next_cycle_id"] == active["id"]
    assert ended["ended"] == active["installed"] == 120
    assert ended["hours"] == 12 and active["hours"] == 0
    assert active["axis_convention"] == "standard"
    assert api.post(path, json=update).status_code == 409
    page = api.get(CYCLES, params={"part_model": "M2", "load_class": "light"}).json()
    assert page["active"] == [active] and page["total"] == 0
    assert api.get(CYCLES, params={"load_class": "heavy"}).json()["items"] == [ended]


def test_failure_evidence_is_bound_once_and_only_after_review(api):
    old = api.post(CYCLES, json=INSTALL).json()["cycle"]
    path = CYCLES + "/" + old["id"]
    data = {"action": "failure", "revision": 1, "hours": 15, "note": "confirmed",
            "order_id": "repair", "at": 120, "replacement": "motor2"}
    with session_scope(tenant_id="alpha") as s:
        s.add(WorkOrderRow(tenant_id="alpha", order_id="repair", device_id=DEVICE,
                           component=PART, state="open", updated=110,
                           details={"title": "inspect motor", "failure_hours": 15}))
    assert api.post(path, json=data).status_code == 409
    with session_scope(tenant_id="alpha") as s:
        s.get(WorkOrderRow, ("alpha", "repair")).state = "closed"
    assert api.post(path, json={**data, "hours": 14}).status_code == 422
    assert api.post(path, json={**data, "order_id": "missing"}).status_code == 422
    result = api.post(path, json=data).json()
    assert result["cycle"]["order_id"] == "repair"
    next_path = CYCLES + "/" + result["replacement"]["id"]
    assert api.post(next_path, json={**data, "at": 150, "replacement": ""}).status_code == 409
    assert api.get(CYCLES).json()["active"] == [result["replacement"]]

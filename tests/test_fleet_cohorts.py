"""Cohort boundaries and explicit metadata in the part ledger."""
import pytest
from fastapi.testclient import TestClient

from data_dog.prognostics import drift
from data_dog.service.app import create_app
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, PartCycle, TelemetryEventRow

KEY = "fleet.simulation.A"
PATH = f"/v1/fleet/devices/{KEY}"
HIP = "joint_motor.front_left_hip"
KNEE = "joint_motor.front_left_knee"
THIGH = "joint_motor.front_left_thigh"
BASE = 1_700_000_000
PROFILE = {"part_model": "M-1", "load_class": "medium"}


def test_unavailable_metrics_do_not_become_measurements():
    assert drift([(BASE, {"temperature": None, "current": True})], {}) == []


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'cohort.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    init_db(url)
    try:
        with session_scope(tenant_id="local") as s:
            s.add(FleetDevice(tenant_id="local", device_id=KEY, serial="A", channel="http",
                              source="simulation", enabled=1))
        with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as client:
            yield client
    finally:
        reset_engine()


def _install(api, part=HIP, **details):
    response = api.post(PATH + "/cycles", json={"component": part, "serial": "target",
                                                "at": BASE, "hours": 5, **details})
    assert response.status_code == 200, response.text
    return response.json()["cycle"]


def _observe(key, *, component=HIP, hours=40, outcome="failure", source="simulation",
             tenant="local", serial="", details=None):
    device = f"fleet.{source}.B"
    with session_scope(tenant_id=tenant) as s:
        if not s.get(FleetDevice, (tenant, device)):
            s.add(FleetDevice(tenant_id=tenant, device_id=device, serial="B", source=source,
                              channel="http", enabled=1))
        s.add(PartCycle(tenant_id=tenant, device_id=device, cycle_id=key,
                        serial=serial or key, component=component, installed=BASE,
                        hours=hours, outcome=outcome, ended=None if outcome == "active" else BASE + 1,
                        details=PROFILE if details is None else details))


def _result(api, **query):
    response = api.get(PATH + "/prognostics", params=query)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_install_replacement_and_filter_keep_independent_metadata(api):
    old = _install(api, part_model=" M-1 ", load_class="medium")
    assert old["part_model"] == "M-1"
    url = PATH + "/cycles/" + old["id"]
    change = dict(revision=1, hours=10, action="preventive", note="换件",
                  replacement_part_model="M-2", replacement_load_class="light")
    assert api.post(url, json=change).status_code == 422
    response = api.post(url, json=dict(change, replacement="new"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["cycle"]["part_model"] == "M-1" and data["cycle"]["load_class"] == "medium"
    new = data["replacement"]
    assert new["part_model"] == "M-2" and new["load_class"] == "light"
    assert new["history"][0]["part_model"] == "M-2"
    archived = api.get(PATH + "/cycles", params=PROFILE).json()
    assert archived["total"] == 1 and not archived["active"]
    active = api.get(PATH + "/cycles", params={"load_class": "light"}).json()
    assert active["total"] == 0 and active["active"][0]["id"] == new["id"]
    assert api.post(url, json=dict(change, replacement="another")).status_code == 409


def test_no_implicit_replacement_profile_and_manual_backfill(api):
    old = _install(api, **PROFILE)
    result = api.post(PATH + "/cycles/" + old["id"], json={
        "revision": 1, "hours": 20, "action": "failure", "note": "失效", "replacement": "fresh",
    }).json()
    new = result["replacement"]
    assert new["part_model"] == "" and new["load_class"] == "unknown"
    assert _result(api)["life"]["cohort"]["status"] == "incomplete"
    url = PATH + "/cycles/" + new["id"]
    assert api.post(url, json={"revision": 1, "hours": 1, "action": "reading",
                               "load_class": "unsupported"}).status_code == 422
    patch = {"revision": 1, "action": "reading", "hours": 1, **PROFILE}
    edited = api.post(url, json=patch).json()["cycle"]
    assert edited["history"][-1]["load_class"] == "medium"
    assert _result(api)["life"]["cohort"]["failed"] == 1
    saved = api.post(url, json={"revision": 2, "action": "reading", "hours": 2}).json()["cycle"]
    assert saved["part_model"] == "M-1" and saved["load_class"] == "medium"


def test_only_exact_cohort_trains_and_includes_right_censoring(api):
    _install(api, **PROFILE)
    for i in range(3):
        _observe(f"failure{i}", hours=10 * (i + 1))
    _observe("still_used", outcome="active", hours=50)
    _observe("planned", outcome="preventive")
    _observe("other_model", details=dict(PROFILE, part_model="M-2"))
    _observe("other_load", details=dict(PROFILE, load_class="heavy"))
    _observe("legacy", details={})
    _observe("unknown", details=dict(PROFILE, part_model="未知"))
    _observe("different_tenant", tenant="another")
    _observe("different_source", source="live")
    _observe("different_position", component=THIGH)
    _observe("same_serial", serial="target")
    life = _result(api, condition="not-a-load-class")["life"]
    assert life["median_h"] == 25 and life["eligible"] == 5
    group = life["cohort"]
    assert group["failed"] == 3 and group["censored"] == 2
    assert group["unknown"] == 2 and group["different"] == 2
    assert group["status"] == "supported"
    assert api.get(PATH + "/prognostics", headers={"X-Tenant-Id": "other"}).status_code == 404


def test_legacy_metadata_is_visible_but_not_pooled(api):
    with session_scope(tenant_id="local") as s:
        s.add(PartCycle(tenant_id="local", device_id=KEY, cycle_id="legacy", component=HIP,
                        installed=BASE, hours=10, details={}))
    for i in range(6):
        _observe(f"old{i}", details={})
    row = api.get(PATH + "/cycles", params={"load_class": "unknown"}).json()["active"][0]
    assert row["load_class"] == "unknown" and row["part_model"] == ""
    life = _result(api)["life"]
    assert life["failed"] == 6 and life["eligible"] == 0
    assert life["median_h"] is None and life["cohort"]["status"] == "incomplete"
    url = PATH + "/cycles/legacy"
    response = api.post(url, json={"revision": 1, "action": "reading", "hours": 11, **PROFILE})
    assert response.status_code == 200, response.text
    life = _result(api)["life"]
    assert life["cohort"]["status"] == "no_matches" and "无可比" in life["note"]


def test_ambiguous_knee_needs_explicit_convention_on_both_sides(api):
    old = _install(api, KNEE, **PROFILE)
    _observe("old", component=KNEE)
    _observe("legacy", component=KNEE, details=dict(PROFILE, axis_convention="legacy"))
    _observe("standard", component=KNEE, details=dict(PROFILE, axis_convention="standard"))
    _observe("thigh", component=THIGH)
    with session_scope(tenant_id="local") as s:
        for code in (0, 1, 2):
            s.add(TelemetryEventRow(
                tenant_id="local", event_id=f"event-{code}", created_day=BASE // 86400,
                device_sn=KEY, component_ref=KNEE, operating_condition="walk",
                occurred_at=f"2023-11-14T22:15:0{code}.000000+00:00",
                metrics={"_fleet_revision": 1, "_fleet_replayed": 0, "_fleet_axes": code,
                         "temperature": 30 + code},
            ))
    result = _result(api)
    assert result["life"]["cohort"]["status"] == "incomplete" and not result["signals"]
    change = {"revision": 1, "action": "reading", "hours": 6, "axis_convention": "legacy"}
    response = api.post(PATH + "/cycles/" + old["id"], json=change)
    assert response.status_code == 200, response.text
    result = _result(api)
    group = result["life"]["cohort"]
    assert group["axis"] == THIGH and group["failed"] == 2 and group["unknown"] == 1
    assert result["signals"][0]["recent"] == 31

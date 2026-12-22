"""Manually labelled fleet reference cohorts, using an isolated local database."""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from data_dog.service.app import create_app
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, FleetLabel, TelemetryEventRow

BASE = 1_700_000_000
THIGH = "joint_motor.front_left_thigh"
KNEE = "joint_motor.front_left_knee"
PATH = "/v1/fleet/devices/fleet.simulation.A/benchmarks"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'benchmark.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    init_db(url)
    try:
        with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as api:
            yield api
    finally:
        reset_engine()


def _record(serial, temperature, *, tenant="local", source="simulation", component=THIGH,
            axes=2, condition="walk", revision=1, kind="normal", replay=0, start=0,
            offsets=(0, 1, 2), duration=3, channel="http"):
    key = f"fleet.{source}.{serial}"
    with session_scope(tenant_id=tenant) as s:
        if not s.get(FleetDevice, (tenant, key)):
            s.add(FleetDevice(tenant_id=tenant, device_id=key, serial=serial, source=source,
                              channel=channel, enabled=1))
        if kind:
            s.add(FleetLabel(tenant_id=tenant, device_id=key, label_id=f"{serial}-{start}",
                             component=component, started=BASE + start, ended=BASE + start + duration,
                             kind=kind, details={"source": source}))
        for step in offsets:
            at = datetime.fromtimestamp(BASE + start + step, timezone.utc)
            s.add(TelemetryEventRow(
                tenant_id=tenant, device_sn=key, event_id=f"{key}-{component}-{start}-{step}",
                created_day=BASE // 86400, occurred_at=at.isoformat(timespec="microseconds"),
                component_ref=component, operating_condition=condition,
                metrics={"_fleet_revision": revision, "_fleet_replayed": replay, "_fleet_axes": axes,
                         "temperature": temperature, "current": -3},
            ))


def _view(client, **params):
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _signals(result):
    return {entry["signal"]: entry for entry in result["signals"]}


def test_peer_device_medians_and_traceable_intervals(client):
    _record("A", 60)
    _record("B", 40)
    _record("B", 40, start=5)
    _record("C", 42, component=KNEE, axes=1)
    _record("D", 120)
    result = _view(client)["result"]
    assert result["axis"] == THIGH and result["condition"] == "walk"
    signals = _signals(result)
    t = signals["temperature"]
    assert (t["peer_count"], t["reference"], t["mad"], t["delta"]) == (3, 42, 2, 18)
    assert t["status"] == "above"
    assert signals["current"]["observed"] == 3 and signals["current"]["status"] == "within"
    assert signals["torque"]["status"] == "insufficient_target"
    peers = {row["serial"]: row for row in result["sources"]}
    assert set(peers) == {"B", "C", "D"}
    assert {label["label_id"] for label in peers["B"]["intervals"]} == {"B-0", "B-5"}
    assert peers["C"]["intervals"][0]["component"] == KNEE


def test_reference_scope_and_unknown_axes(client):
    _record("A", 55)
    _record("B", 40, source="live")
    _record("C", 40, kind="fault")
    _record("D", 40, kind="withdrawn")
    _record("E", 40, condition="rest")
    _record("F", 40, revision=2)
    _record("G", 40, replay=1)
    _record("H", 40, tenant="other")
    _record("I", 40, component=KNEE, axes=0)
    _record("J", 40, component=KNEE, axes=2)
    _record("K", 40, kind=None)
    _record("L", 40, channel="file", replay=1)
    result = _view(client)["result"]
    assert result["sources"] == []
    t = _signals(result)["temperature"]
    assert t["peer_count"] == 0 and t["reference"] is None and t["delta"] is None
    assert t["status"] == "insufficient_peers"
    assert client.get(PATH, headers={"X-Tenant-Id": "other"}).status_code == 404


def test_half_open_labels_and_repeated_frames_do_not_inflate_support(client):
    _record("A", 44, kind=None)
    _record("B", 40, duration=2)
    _record("C", 40, offsets=(0, .1, .2, .3))
    _record("D", 40)
    result = _view(client)["result"]
    assert _signals(result)["temperature"]["peer_count"] == 1
    peers = {row["serial"]: row for row in result["sources"]}
    assert peers["B"]["windows"]["temperature"] == 2
    assert peers["C"]["windows"]["temperature"] == 1


def test_ambiguous_knee_requires_same_leg_and_instant(client):
    _record("A", 42, component=KNEE, axes=0, kind=None)
    _record("A", 44, component="joint_motor.front_right_calf", axes=0, kind=None)
    _record("A", 43, component="joint_motor.front_left_calf", axes=0, start=30, kind=None)
    assert THIGH not in _view(client)["axes"]
    _record("A", 44, component="joint_motor.front_left_calf", axes=0, kind=None)
    t = _signals(_view(client, axis=THIGH)["result"])["temperature"]
    assert t["observed"] == 42


def test_unknown_operating_condition_has_no_comparison(client):
    _record("A", 45, condition="unknown")
    assert _view(client)["result"] is None


def test_file_archive_and_target_history_are_separate(client):
    _record("A", 90, channel="file", replay=1, kind=None)
    _record("A", 35, channel="file", replay=1, kind=None, start=65)
    _record("A", 72, channel="file", replay=1, kind=None, condition="run", start=70)
    _record("B", 41, channel="file", replay=1)
    _record("C", 41)
    data = _view(client, axis=THIGH, condition="walk")
    assert data["archive"] and data["conditions"] == ["run", "walk"]
    assert [p["serial"] for p in data["result"]["sources"]] == ["B"]
    t = _signals(data["result"])["temperature"]
    assert t["windows"] == 3 and t["observed"] == 35


def test_unsupported_profile_is_never_silently_pooled(client):
    _record("A", 43)
    _record("B", 42)
    with session_scope(tenant_id="local") as s:
        peer = s.get(FleetDevice, ("local", "fleet.simulation.B"))
        peer.config = {"model": "other"}
    assert _view(client)["result"]["sources"] == []

"""Isolated fleet integration checks. No network or hardware required."""
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from data_dog.alerting.outbox import make_device_ref
from data_dog.fleet_worker import Collector, low_state
from data_dog.maintenance import lifetime
from data_dog.service.app import create_app
from data_dog.service.fleet import claim, ingest
from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.stream.base import QueueSource, StreamMessage

root = "/v1/fleet"
key = "fleet.simulation.A"
part = "joint_motor.front_left_hip"
profile = dict(serial="A", source="simulation", channel="file", enabled=True, torque=6)
headers = {"X-Device-Sn": key}


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'fleet.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    init_db(url)
    with TestClient(create_app(), headers={"X-Tenant-Id": "local"}) as client:
        response = client.post(root+"/devices", json={"devices": [profile, dict(profile, source="live")]})
        assert response.status_code == 200, response.text
        yield client
    reset_engine()


def event(i):
    stamp = f"2026-10-01T10:00:{i:02d}Z"
    return dict(event_id=str(i), device_sn="A", vendor="unitree", model="go2",
                protocol_version="motor-log-v2", firmware="3.2.1", sequence=i, occurred_at=stamp,
                received_at=stamp, component_hint=part,
                payload_inline=json.dumps({"temperature": 92+i, "torque": -8, "q": .2}))


def test_ingest_replay_and_plan(api):
    for batch in ([event(i) for i in range(6)], [event(6)]):
        output = api.post(root+"/collect", headers=headers, json={"events": batch})
        assert output.status_code == 200, output.text
        assert output.json()["accepted"] == len(batch)
    assert api.post(root+"/collect", headers=headers, json={"events": batch}).json()["duplicates"] == 1
    bad = dict(event(7), device_sn="B")
    assert api.post(root+"/collect", headers=headers, json={"events": [bad]}).status_code == 422
    path = root+"/devices/"+key
    first = api.get(path+"/history", params={"limit": 4}).json()
    assert len(first["items"]) == 4 and first["items"][0]["metrics"]["q"] == .2
    assert first["health"][0]["combined"] and first["health"][0]["level"] == "urgent"
    older = api.get(path+"/history", params={"before": first["before"]}).json()
    assert len(older["items"]) == 3 and older["before"] is None
    assert len(api.get(path+"/history", params={"start": "2026-10-01T18:00:06+08:00"}).json()["items"]) == 1
    assert not api.get(root+"/devices/fleet.live.A/history").json()["items"]
    assert api.get(path+"/history", headers={"X-Tenant-Id": "other"}).status_code == 404
    plan = api.post(path+"/plan").json()["items"]
    assert plan[0]["urgent"] and plan == api.post(path+"/plan").json()["items"]
    assert api.get(root+"/overview").json()["pending"] == 1


def test_atomic_configuration(api):
    response = api.post(root+"/devices", json={"devices": [dict(profile, serial="B"), profile]})
    assert response.status_code == 409
    assert api.get(root+"/devices").json()["total"] == 2
    update = dict(profile, revision=1, enabled=False)
    assert api.post(root+"/devices", json={"devices": [update]}).json()["items"][0]["revision"] == 2
    assert api.post(root+"/collect", headers=headers, json={"events": [event(0)]}).status_code == 409


def test_work_order_and_lifetime(api):
    with session_scope(tenant_id="local") as s:
        repo.save_alert(s, dict(event_id="alert", state="confirmed", component_ref=part,
                               device_ref=make_device_ref(key)), tenant_id="local")
    payload = dict(device_id="ignored", component=part, event_id="alert", title="repair")
    path = root+"/orders"
    order = api.post(path, json=payload).json()["order"]
    assert order["device_id"] == key == api.post(path, json=payload).json()["order"]["device_id"]
    assert api.post("/v1/feedback", json={"event_id": "alert", "kind": "repaired"}).status_code == 409
    for action in ("assign", "repair", "return", "repair", "pass"):
        body = dict(action=action, revision=order["revision"], note="check", owner="tech")
        if action == "repair":
            body["failure_hours"] = 210
        uri = path+"/"+order["id"]
        result = api.post(uri, json=body)
        assert result.status_code == 200, result.text
        order = result.json()["order"]
        assert api.post(uri, json=body).status_code == 409
    assert order["state"] == "closed" and len(order["history"]) == 6
    with session_scope(tenant_id="local") as s:
        assert repo.get_alert(s, "alert", tenant_id="local")["state"] == "closed"
    for k, n in [(key, 1), ("fleet.live.A", 0)]:
        life = api.get(root+"/devices/"+k+"/lifetime", params={"component": part, "age": 100}).json()
        assert life["eligible"] == n and life["median_h"] is None
    result = lifetime([10, 80, 90, 100, 110, 120, 130], 50)
    assert result["eligible"] == 6 and result["median_h"] == 55 and result["mae_h"] == 30


def test_collectors_and_takeover(api, monkeypatch):
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", key)
    config = dict(profile, revision=1, channel="dds")
    api.post(root+"/devices", json={"devices": [config]}).raise_for_status()
    monkeypatch.setattr(Collector, "open", lambda self, spec: QueueSource())
    first, second = Collector("local", "node1"), Collector("local", "node2")
    first.sync()
    second.sync()
    assert key in first.sources and not second.sources
    frame = SimpleNamespace(imu_state=SimpleNamespace(rpy=[.1, .2, .3]), tick=2,
                            motor_state=[SimpleNamespace(temperature=60+i, tau_est=i, q=.2)
                                         for i in range(12)])
    messages = low_state(frame, "3.2.1", "2026-12-01T00:00:00Z")
    assert len(messages) == 12
    for message in messages:
        first.sources[key][1].push(StreamMessage(message, None))
    first.consume()
    assert first.accepted == 12, first.errors
    assert len(api.get(root+"/nodes").json()["items"]) == 2
    with session_scope(tenant_id="local") as s:
        assert claim(s, "local", key, "node2", 2, time.time()+31)
    second.sync()
    assert key in second.sources
    with session_scope(tenant_id="local") as s, pytest.raises(Exception, match="租约"):
        ingest(s, "local", key, messages, auth={}, node="node1", revision=2)
    first.sync()
    assert not first.sources

"""Maintenance review and recurring service at a simulated site."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from data_dog.service.app import create_app
from data_dog.storage.db import get_engine, reset_engine
from data_dog.storage.migrations import upgrade_head

ROOT = "/v1/fleet"
BASE = ROOT + "/maintenance"
PLANS = BASE + "/plans"
KEY = "fleet.simulation.D0"
PART = "joint_motor.front_left_hip"
DAY = 86400


@pytest.fixture
def api(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'plans.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    reset_engine()
    upgrade_head(url)
    with TestClient(create_app(), headers={"X-Tenant-Id": "site"}) as client:
        batch = [dict(serial="D" + str(i), source="simulation", channel="file", enabled=True)
                 for i in range(12)]
        response = client.post(ROOT + "/devices", json={"devices": [
            *batch, dict(batch[0], source="live")]})
        assert response.is_success, response.text
        yield client
    reset_engine()


def policy(days=0):
    return dict(device_id=KEY, component=PART, interval_days=30, lead_days=3,
                due=int(time.time()) + days * DAY, revision=0, enabled=True)


def approve(row):
    return {k: row[k] for k in ("device_id", "component", "revision", "due")} | {"note": "checked"}


def test_schedule_requires_approval_and_restarts_after_review(api):
    save = BASE + "/schedules"
    assert api.post(save, json=policy(-1)).is_success
    assert api.post(save, json=policy(-1)).status_code == 409
    assert api.get(PLANS, params={"source": "live"}).json()["schedules"] == []
    assert api.get(PLANS, headers={"X-Tenant-Id": "other"}).json()["schedules"] == []
    schedule = api.get(PLANS).json()["schedules"][0]
    assert schedule["status"] == "overdue"
    assert api.get(ROOT + "/orders").json()["total"] == 0
    request = approve(schedule)
    for payload in (dict(request, due=1), dict(request, revision=0)):
        assert api.post(BASE + "/approve", json=payload).status_code == 409
    assert api.post(BASE + "/approve", json=request, headers={"X-Tenant-Id": "b"}).status_code == 404
    response = api.post(BASE + "/approve", json=request)
    assert response.is_success, response.text
    order = response.json()["order"]
    assert order["state"] == "open" and order["due"] == schedule["due"]
    assert api.post(BASE + "/approve", json=request).status_code == 409
    for action in ("assign", "repair", "return", "repair", "pass"):
        current = api.get(PLANS).json()["schedules"][0]
        assert current["status"] == "in_progress" and current["order_id"] == order["id"]
        assert api.post(save, json=dict(policy(), revision=current["revision"])).status_code == 409
        order = api.post(ROOT + "/orders/" + order["id"], json=dict(
            revision=order["revision"], action=action, owner="technician", note="verified")).json()["order"]
    next_plan = api.get(PLANS).json()["schedules"][0]
    assert next_plan["status"] == "scheduled"
    assert abs(next_plan["due"] - order["updated"] - 30 * DAY) < 1
    assert api.post(BASE + "/approve", json=approve(next_plan)).status_code == 409


def test_upcoming_edit_pause_and_existing_order(api):
    save = BASE + "/schedules"
    assert api.post(save, json=dict(policy(), interval_days=0)).status_code == 422
    assert api.post(save, json=dict(policy(), component=" ")).status_code == 422
    assert api.post(save, json=policy(2)).is_success
    row = api.get(PLANS).json()["schedules"][0]
    assert row["status"] == "due_soon"
    assert api.post(save, json=dict(policy(1), revision=1, enabled=False)).is_success
    assert api.get(PLANS).json()["schedules"][0]["status"] == "paused"
    assert api.post(BASE + "/approve", json=approve(row)).status_code == 409
    assert api.post(save, json=dict(policy(1), revision=2)).is_success
    row = api.get(PLANS).json()["schedules"][0]
    api.post(ROOT + "/orders", json={"device_id": KEY, "component": PART, "title": "existing"})
    assert api.post(BASE + "/approve", json=approve(row)).status_code == 409
    assert api.get(ROOT + "/orders").json()["total"] == 1


def test_simultaneous_approvals_and_verified_case_accounting(api):
    assert api.post(BASE + "/schedules", json=policy(-1)).is_success
    request = approve(api.get(PLANS).json()["schedules"][0])
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: api.post(BASE + "/approve", json=request).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    orders = api.get(ROOT + "/orders").json()
    assert orders["total"] == 1
    order = orders["items"][0]
    for action in ("assign", "repair", "pass"):
        body = dict(action=action, revision=order["revision"], note="checked torque", owner="tech")
        if action == "repair":
            body.update(repair_cost_fen=7800, repair_minutes=45, interval_hours=236.5)
        order = api.post(ROOT + "/orders/" + order["id"], json=body).json()["order"]
    stats = api.get(BASE + "/stats?source=simulation").json()
    assert (stats["total_fen"], stats["mttr_minutes"], stats["mtbf_hours"]) == (7800, 45, 236.5)
    assert api.get(ROOT + "/repair-cases?source=simulation&q=torque").json()["total"] == 1
    assert api.get(ROOT + "/repair-cases?source=live").json()["total"] == 0


def frame(index, stamp, hot):
    when = datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()
    return [dict(event_id=f"sim-{index}-{stamp}-{leg}-{axis}", sequence=stamp, device_sn=f"D{index}",
                 vendor="unitree", model="go2", firmware="3.2.1", protocol_version="motor-log-v2",
                 occurred_at=when, received_at=when, component_hint=f"joint_motor.{leg}_{axis}",
                 payload_inline=json.dumps({"simulation": True, "axis_convention": "standard",
                     "temperature": 101 if hot and leg == "front_left" and axis == "hip" else 45}))
            for leg in ("front_left", "front_right", "rear_left", "rear_right")
            for axis in ("hip", "thigh", "knee")]


def test_frame_uses_one_sqlite_batch_and_replay_is_idempotent(api):
    engine = get_engine()
    inserts = []

    def capture(conn, cursor, stmt, params, context, many):
        if "INSERT INTO telemetry_events" in stmt:
            inserts.append((many, len(params)))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        payload = {"events": frame(0, int(time.time()) - 20, True)}
        headers = {"X-Device-Sn": KEY}
        first = api.post(ROOT + "/collect", headers=headers, json=payload).json()
        retry = api.post(ROOT + "/collect", headers=headers, json=payload).json()
        assert first["accepted"] == retry["duplicates"] == 12
        assert inserts == [(True, 12)]
        replay = api.get(ROOT + "/devices/" + KEY + "/history").json()
        assert len(replay["items"]) == 12 and replay["monitor"]["quality"]["coverage"] == 100
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_external_writer_returns_retryable_error(api, monkeypatch):
    import sqlite3

    from sqlalchemy.exc import OperationalError

    from data_dog.service.routes import fleet

    def locked(*args, **kwargs):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = 5
        raise OperationalError("update", {}, error)
    monkeypatch.setattr(fleet, "ingest", locked)
    result = api.post(ROOT + "/collect", headers={"X-Device-Sn": KEY},
                      json={"events": frame(0, int(time.time()), True)})
    assert result.status_code == 503 and result.headers["retry-after"] == "1"


def test_parallel_simulated_fleet_review_and_recovery(api):
    start = int(time.time()) - 600

    rounds = int(os.getenv("DD_FLEET_SIM_ROUNDS", "1"))
    assert 1 <= rounds <= 50

    def submit(task):
        turn, index = task
        headers = {"X-Device-Sn": f"fleet.simulation.D{index}"}
        events = [e for t in range(10) for e in frame(
            index, start + turn * 10 + t, index % 2 == 0 and turn == rounds - 1 and t >= 8)]
        before = time.perf_counter()
        result = api.post(ROOT + "/collect", headers=headers, json={"events": events})
        assert result.is_success, result.text
        assert result.json()["accepted"] == len(events)
        return time.perf_counter() - before

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        times = sorted(elapsed for turn in range(rounds)
                       for elapsed in pool.map(submit, [(turn, i) for i in range(12)]))
    duration = time.perf_counter() - started
    print(f"events={1440 * rounds} seconds={duration:.2f} batches={len(times)} "
          f"batch_p95_ms={times[(len(times) * 95 - 1) // 100] * 1000:.1f}")
    assert api.get(ROOT + "/orders").json()["total"] == 0
    assert api.get(PLANS + "?source=live").json()["warnings"] == []
    warnings = api.get(PLANS).json()["warnings"]
    assert {w["device_id"] for w in warnings} == {f"fleet.simulation.D{i}" for i in range(0, 12, 2)}
    assert all(w["component"] == PART for w in warnings)
    for w in warnings:
        body = {"peak_event": w["peak_event"], "note": "verified", "from_plan": True}
        path = ROOT + "/warnings/" + w["warning_id"] + "/order"
        if w["device_id"] == KEY:
            assert api.post(ROOT + "/collect", headers={"X-Device-Sn": KEY},
                            json={"events": frame(0, start + rounds * 10, False)}).is_success
            assert api.post(path, json=body).status_code == 409
        else:
            assert api.post(path, json=body).is_success
            assert api.post(path, json=body).status_code == 409
    assert api.get(PLANS).json()["warnings"] == []
    assert api.get(ROOT + "/orders").json()["total"] == 5

"""SSE coalescing and bounded trends. No external broker or application startup."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from data_dog.service import fleet_stream
from data_dog.service.routes import fleet_monitor as route
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, FleetMinute, FleetMonitor

KEY = "fleet.simulation.A"


def test_stream_shares_snapshot_and_deltas_without_replaying_missed_queues(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(fleet_stream, "clock", lambda: now[0])
    calls = []

    def read(tenant, device, previous, refresh):
        calls.append((tenant, device, refresh))
        seq = len(calls)
        return fleet_stream.Snapshot((1, seq, True), frozenset(), [],
                                     f"full-{seq}", f"delta-{seq}")

    async def scenario():
        hub = fleet_stream.StreamHub()
        a, b = hub.subscribe("local", KEY), hub.subscribe("local", KEY)
        assert await asyncio.gather(a.poll(read), b.poll(read)) == ["full-1", "full-1"]
        assert await a.poll(read) is None
        now[0] = .5
        assert await asyncio.gather(a.poll(read), b.poll(read)) == ["delta-2", "delta-2"]
        late = hub.subscribe("local", KEY)
        assert await late.poll(read) == "full-2"
        now[0] = 1
        assert await a.poll(read) == "delta-3"
        now[0] = 10
        assert await a.poll(read) == "delta-4"
        assert await b.poll(read) == "full-4"
        assert calls == [("local", KEY, flag) for flag in (True, False, False, True)]
        for sub in (a, b, late):
            sub.close()
        replacement = hub.subscribe("local", KEY)
        assert await replacement.poll(read) == "full-5"
        replacement.close()

    asyncio.run(scenario())


def test_limits_and_idempotent_release():
    hub = fleet_stream.StreamHub(total=3, per_tenant=2, per_device=1)
    sub = hub.subscribe("local", KEY)
    def blocked(tenant, device):
        with pytest.raises(HTTPException) as error:
            hub.subscribe(tenant, device)
        assert error.value.status_code == 429
    blocked("local", KEY)
    other = hub.subscribe("local", "B")
    blocked("local", "C")
    foreign = hub.subscribe("foreign", KEY)
    blocked("third", KEY)
    sub.close()
    sub.close()
    new = hub.subscribe("third", KEY)
    with pytest.raises(HTTPException):
        hub.subscribe("fourth", KEY)
    other.close()
    foreign.close()
    new.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "stream.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    reset_engine()
    init_db(url)
    try:
        for tenant in ("local", "foreign"):
            with session_scope(tenant_id=tenant) as s:
                s.add(FleetDevice(tenant_id=tenant, device_id=KEY, serial="A",
                                  source="simulation", channel="file", enabled=1,
                                  config={"name": tenant, "temperature": 80}))
                for t in (-3600, -60, 7200, 7260):
                    s.add(FleetMinute(tenant_id=tenant, device_id=KEY, minute=t,
                                      samples=1 if tenant == "local" else 100,
                                      crossings=int(t >= 0), temperature=55 if t == 7260 else 44))
        yield
    finally:
        reset_engine()


def test_sse_isolates_tenants_and_releases_on_disconnect_or_cancel(db, monkeypatch):
    async def scenario():
        hub = fleet_stream.StreamHub(total=2)
        monkeypatch.setattr(route, "stream_hub", lambda: hub)
        request = AsyncMock()
        request.is_disconnected.return_value = False
        a, b = await asyncio.gather(route.stream(KEY, request, "local"),
                                    route.stream(KEY, request, "foreign"))
        for r, tenant in ((a, "local"), (b, "foreign")):
            body = await anext(r.body_iterator)
            assert json.loads(body.removeprefix("data: "))["device"]["name"] == tenant
        await a.body_iterator.aclose()
        await b.body_iterator.aclose()
        with pytest.raises(HTTPException) as error:
            await route.stream("missing", request, "local")
        assert error.value.status_code == 404
        r = await route.stream(KEY, request, "local")

        async def cancel(_message):
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await r({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), cancel)

        # Both slots must be available, even when cancellation preceded iteration.
        one = hub.subscribe("a", KEY)
        two = hub.subscribe("b", KEY)
        one.close()
        two.close()

    asyncio.run(scenario())


def test_trends_preserve_gap_and_pre_epoch_floor(db):
    page = route.trends(KEY, "local", "hour", 4, None)
    assert (page["start"], page["end"]) == (-3600, 10800)
    assert [(r["at"], r["samples"], r["crossings"], r["temperature"], r["current"])
            for r in page["items"]] == [(-3600, 2, 0, 44, None), (7200, 2, 2, 55, None)]
    short = route.trends(KEY, "local", "minute", 2, 7200)
    assert [r["at"] for r in short["items"]] == [7200]
    empty = route.trends(KEY, "local", "hour", 2, 7199)
    assert (empty["start"], empty["end"], empty["items"]) == (0, 7200, [])
    assert route.trends(KEY, "local", "day", 60, -1)["items"][0]["at"] == -86400
    long = route.trends(KEY, "local", "day", 180, 119 * 86400)
    assert long["start"] == -60 * 86400
    assert [r["at"] for r in long["items"]] == [-86400, 0]


def seed_frames(revision, *ids):
    frames = [{"event_id": str(i), "occurred_at": str(i)} for i in ids]
    joint = {"time": ids[-1], "sample": frames[-1], "windows": {}}
    with session_scope(tenant_id="local") as s:
        device = s.get(FleetDevice, ("local", KEY))
        device.channel = "http"
        device.revision = revision
        device.last_seen = ids[-1]
        s.merge(FleetMonitor(tenant_id="local", device_id=KEY, revision=revision, updated=ids[-1], snapshot={
            "joints": {"joint_motor.front_left_hip": joint}, "frames": frames,
        }))


def frame_ids(body):
    return [r["event_id"] for r in json.loads(body.removeprefix("data: "))["items"]]


def test_packet_deduplicates_frames_and_heartbeats(db):
    seed_frames(1, 1, 2)
    first = route._packet("local", KEY, None, True)
    assert frame_ids(first.initial) == ["2"]
    assert route._packet("local", KEY, first, False) is None
    seed_frames(1, 2, 3, 4)
    next_packet = route._packet("local", KEY, first, False)
    assert frame_ids(next_packet.delta) == ["3", "4"]
    assert frame_ids(next_packet.initial) == ["4"]
    heartbeat = route._packet("local", KEY, next_packet, True)
    assert frame_ids(heartbeat.delta) == []
    assert frame_ids(heartbeat.initial) == ["4"]


def test_packet_resets_even_when_revision_reuses_event_ids(db):
    seed_frames(1, 1, 2)
    first = route._packet("local", KEY, None, True)
    seed_frames(2, 1, 2)
    updated = route._packet("local", KEY, first, False)
    assert frame_ids(updated.delta) == ["2"]
    assert updated.delta == updated.initial
    assert updated.version[0] == 2

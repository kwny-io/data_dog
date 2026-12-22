"""Cross-replica reservations with in-memory Redis only."""
import asyncio
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from data_dog.service import fleet_stream_limits as limits
from data_dog.service.fleet_stream import Snapshot, StreamHub
from data_dog.service.routes import fleet_monitor as route


@pytest.mark.redis
@pytest.mark.skipif(not os.getenv("DD_TEST_REDIS_URL"), reason="requires isolated Redis")
def test_shared_reservations_on_real_redis(monkeypatch):
    url = os.environ["DD_TEST_REDIS_URL"]
    monkeypatch.setenv("DD_FLEET_SSE_REDIS_ENABLED", "1")
    monkeypatch.setenv("DD_FLEET_SSE_DEVICE_LIMIT", "1")
    monkeypatch.setenv("DD_REDIS_URL", url)
    monkeypatch.setattr(limits, "PREFIX", "dd:{fleet-check-" + uuid.uuid4().hex + "}:")
    first = limits.make_lease("test", "device")
    limits._client.cache_clear()
    second = limits.make_lease("test", "device")
    assert first.client is not second.client
    try:
        first.acquire()
        assert first._reserve(True)
        with pytest.raises(HTTPException) as exc:
            second.acquire()
        assert exc.value.status_code == 429
        first.release()
        second.acquire()
        assert second._reserve(True)
    finally:
        first.release()
        second.release()
    assert sum(first.client.zcard(k) for k in first.keys) == 0


@pytest.fixture()
def clients(monkeypatch):
    fake = pytest.importorskip("fakeredis")
    server = fake.FakeServer()
    pair = [fake.FakeRedis(server=server, decode_responses=True) for _ in range(2)]
    monkeypatch.setenv("DD_FLEET_SSE_REDIS_ENABLED", "1")
    monkeypatch.setenv("DD_FLEET_SSE_GLOBAL_LIMIT", "3")
    monkeypatch.setenv("DD_FLEET_SSE_TENANT_LIMIT", "2")
    monkeypatch.setenv("DD_FLEET_SSE_DEVICE_LIMIT", "1")
    monkeypatch.setattr(limits, "_client", lambda _: pair[0])
    return pair


def test_disabled_does_not_open_redis_and_bad_config_fails_closed(monkeypatch):
    client = Mock()
    monkeypatch.setattr(limits, "_client", client)
    monkeypatch.delenv("DD_FLEET_SSE_REDIS_ENABLED", raising=False)
    assert limits.make_lease("one", "A") is None
    client.assert_not_called()
    monkeypatch.setenv("DD_FLEET_SSE_REDIS_ENABLED", "1")
    monkeypatch.setenv("DD_FLEET_SSE_TENANT_LIMIT", "0")
    with pytest.raises(HTTPException) as exc:
        limits.make_lease("one", "A")
    assert exc.value.status_code == 503


def test_replicas_share_all_three_caps_and_release_only_their_slot(clients, monkeypatch):
    def admit(replica, tenant, key):
        monkeypatch.setattr(limits, "_client", lambda _: clients[replica])
        lease = limits.make_lease(tenant, key)
        lease.acquire()
        return lease

    def blocked(tenant, key):
        with pytest.raises(HTTPException) as exc:
            admit(1, tenant, key)
        assert exc.value.status_code == 429

    a = admit(0, "one", "A")
    blocked("one", "A")
    b = admit(1, "one", "B")
    blocked("one", "C")
    c = admit(0, "two", "A")
    blocked("three", "C")
    a.release()
    d = admit(1, "one", "A")
    a.release()
    blocked("one", "A")
    for lease in (b, c, d):
        lease.release()
    assert clients[0].dbsize() == 0


def test_parallel_admission_is_atomic(clients):
    def attempt(_):
        lease = limits.make_lease("one", "A")
        try:
            lease.acquire()
        except HTTPException as exc:
            assert exc.status_code == 429
            return False
        return True
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1


def test_crashed_lease_expires_and_cannot_renew_into_replacement(clients, monkeypatch):
    now = [100.]
    monkeypatch.setattr(limits, "clock", lambda: now[0])
    lease = limits.make_lease("one", "A")
    lease.acquire()
    client = clients[1]
    assert len(lease.keys) == 3
    for key in lease.keys:
        assert 0 < client.ttl(key) <= 60
        client.zadd(key, {lease.token: 1})
    new = limits.make_lease("one", "A")
    new.acquire()
    now[0] += 11
    assert not asyncio.run(lease.ensure())
    lease.release()
    assert all(client.zcard(key) == 1 for key in new.keys)
    new.release()


def test_renewal_only_when_due_and_failures_stop_delivery(clients, monkeypatch):
    now = [100.]
    monkeypatch.setattr(limits, "clock", lambda: now[0])
    lease = limits.make_lease("one", "A")
    lease.acquire()
    client = clients[0]
    previous = client.zscore(lease.keys[0], lease.token)
    assert asyncio.run(lease.ensure())
    assert client.zscore(lease.keys[0], lease.token) == previous
    now[0] += 11
    assert asyncio.run(lease.ensure())
    assert client.zscore(lease.keys[0], lease.token) > previous
    monkeypatch.setattr(client, "pipeline", Mock(side_effect=RuntimeError("private")))
    now[0] += 11
    assert not asyncio.run(lease.ensure())
    lease.release()  # Redis outage must not mask the original disconnect.


def test_route_releases_normal_and_failed_connections(clients, monkeypatch):
    hub = StreamHub()
    monkeypatch.setattr(route, "stream_hub", lambda: hub)
    reader = Mock(return_value=Snapshot((1, 1., True), frozenset(), [], "first", "delta"))
    monkeypatch.setattr(route, "_packet", reader)

    async def exercise():
        req = AsyncMock()
        req.is_disconnected.return_value = False
        response = await route.stream("A", req, "one")
        assert await anext(response.body_iterator) == "first"
        assert clients[0].dbsize() == 3
        await response.body_iterator.aclose()
        assert hub.count == clients[0].dbsize() == 0
        pending = await route.stream("A", req, "one")

        async def cancel(_message):
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await pending({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), cancel)
        assert hub.count == clients[0].dbsize() == 0
        reader.side_effect = HTTPException(404, "unknown")
        with pytest.raises(HTTPException) as missing:
            await route.stream("B", req, "one")
        assert missing.value.status_code == 404
        assert hub.count == clients[0].dbsize() == 0
        monkeypatch.setattr(clients[0], "pipeline", Mock(side_effect=RuntimeError("private")))
        with pytest.raises(HTTPException) as offline:
            await route.stream("C", req, "one")
        assert offline.value.status_code == 503
        assert "private" not in str(offline.value.detail)
        assert hub.count == 0

    asyncio.run(exercise())


def test_lease_fails_closed_after_slow_consumer_pauses_past_ttl(clients, monkeypatch):
    now = [150.]
    monkeypatch.setattr(limits, "clock", lambda: now[0])
    lease = limits.make_lease("one", "A")
    lease.acquire()
    now[0] += 31
    assert not asyncio.run(lease.ensure())
    lease.release()
    assert clients[0].dbsize() == 0

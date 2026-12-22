"""Demand-driven SSE snapshots shared on one ASGI event loop."""
from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic as clock
from typing import Any
from weakref import WeakKeyDictionary

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool


@dataclass(frozen=True)
class Snapshot:
    version: tuple[int, float, bool]
    seen: frozenset[str]
    health: list[dict[str, Any]]
    initial: str
    delta: str


Reader = Callable[[str, str, Snapshot | None, bool], Snapshot | None]
POLL_SECONDS = .5
HEARTBEAT_SECONDS = 10


@dataclass
class _Channel:
    readers: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    snapshot: Snapshot | None = None
    generation: int = 0
    next_poll: float = 0
    refresh_at: float = 0


class StreamHub:
    """No background pollers or subscriber queues. Counters are loop-local."""

    def __init__(self, total: int = 256, per_tenant: int = 64, per_device: int = 16):
        self.total, self.per_tenant, self.per_device = total, per_tenant, per_device
        self.count = 0
        self.tenants: Counter[str] = Counter()
        self.channels: dict[tuple[str, str], _Channel] = {}

    def subscribe(self, tenant: str, key: str) -> Subscription:
        channel = self.channels.get((tenant, key))
        if (self.count >= self.total or self.tenants[tenant] >= self.per_tenant
                or (channel is not None and channel.readers >= self.per_device)):
            raise HTTPException(429, "实时订阅数已达上限，请稍后重连",
                                headers={"Retry-After": "3"})
        if channel is None:
            channel = self.channels[tenant, key] = _Channel()
        self.count += 1
        self.tenants[tenant] += 1
        channel.readers += 1
        return Subscription(self, tenant, key, channel)


@dataclass
class Subscription:
    hub: StreamHub
    tenant: str
    key: str
    channel: _Channel
    generation: int = 0
    closed: bool = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.hub.count -= 1
        self.hub.tenants[self.tenant] -= 1
        if not self.hub.tenants[self.tenant]:
            del self.hub.tenants[self.tenant]
        self.channel.readers -= 1
        if not self.channel.readers:
            del self.hub.channels[self.tenant, self.key]

    async def poll(self, read: Reader) -> str | None:
        c = self.channel
        async with c.lock:
            now = clock()
            if c.snapshot is None or now >= c.next_poll:
                refresh = c.snapshot is None or now >= c.refresh_at
                new = await run_in_threadpool(read, self.tenant, self.key, c.snapshot, refresh)
                c.next_poll = clock() + POLL_SECONDS
                if new is not None:
                    c.snapshot = new
                    c.generation += 1
                    if refresh:
                        c.refresh_at = clock() + HEARTBEAT_SECONDS
            if c.snapshot is None:
                raise RuntimeError("设备首帧不可用")
            if self.generation == c.generation:
                return None
            # New and lagging clients resynchronise from joints, never a partial delta.
            reset = not self.generation or self.generation + 1 != c.generation
            self.generation = c.generation
            return c.snapshot.initial if reset else c.snapshot.delta


_hubs: WeakKeyDictionary[asyncio.AbstractEventLoop, StreamHub] = WeakKeyDictionary()
_guard = Lock()


def stream_hub() -> StreamHub:
    loop = asyncio.get_running_loop()
    with _guard:
        hub = _hubs.get(loop)
        if hub is None:
            hub = _hubs[loop] = StreamHub()
        return hub

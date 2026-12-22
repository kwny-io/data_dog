"""Optional cross-worker admission for live fleet SSE. Disabled by default."""
from __future__ import annotations

import hashlib
import json
import random
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from time import monotonic as clock
from typing import Any

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from ..settings import _get, redis_url

TTL = 30
RENEW = 10
PREFIX = "dd:{fleet-sse}:v1:"  # all transaction keys in one Redis hash slot


def unavailable() -> HTTPException:
    return HTTPException(503, "共享实时订阅服务暂不可用", headers={"Retry-After": "3"})


@lru_cache(maxsize=1)
def _client(url: str) -> Any:
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    return redis.Redis.from_url(url, protocol=2, socket_connect_timeout=1, socket_timeout=1,
                                retry=Retry(NoBackoff(), 0))


def _scope(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def make_lease(tenant: str, key: str) -> Lease | None:
    flag = _get("DD_FLEET_SSE_REDIS_ENABLED", default="0").lower()
    if flag in {"0", "false", "off", "no"}:
        return None
    if flag not in {"1", "true", "on", "yes"}:
        raise unavailable()
    try:
        caps = tuple(int(_get(f"DD_FLEET_SSE_{name}_LIMIT", default=str(default)))
                     for name, default in (("GLOBAL", 256), ("TENANT", 64), ("DEVICE", 16)))
        if min(caps) < 1:
            raise ValueError("invalid SSE cap")
        keys = (PREFIX + "all", PREFIX + "t:" + _scope(tenant),
                PREFIX + "d:" + _scope(tenant, key))
        return Lease(_client(redis_url()), keys, caps, uuid.uuid4().hex)
    except Exception:
        raise unavailable() from None


@dataclass
class Lease:
    client: Any
    keys: tuple[str, ...]
    caps: tuple[int, ...]
    token: str
    refreshed: float | None = None

    def _reserve(self, renew: bool) -> bool:
        from redis.exceptions import WatchError

        started = clock()
        for attempt in range(12):
            try:
                with self.client.pipeline() as pipe:
                    pipe.watch(*self.keys)
                    sec, usec = pipe.time()
                    now = sec + usec / 1_000_000
                    for key, cap in zip(self.keys, self.caps, strict=True):
                        if renew:
                            # A stale owner must never resurrect a lost reservation.
                            if (pipe.zscore(key, self.token) or 0) <= now:
                                return False
                        elif pipe.zcount(key, f"({now}", "+inf") >= cap:
                            return False
                    if clock() - started >= RENEW:
                        raise unavailable()
                    pipe.multi()
                    for key in self.keys:
                        pipe.zremrangebyscore(key, "-inf", now)
                        pipe.zadd(key, {self.token: now + TTL})
                        # Idle keys disappear even if every subscriber crashed.
                        pipe.expire(key, TTL * 2)
                    pipe.execute()
                    self.refreshed = started
                    return True
            except WatchError:
                time.sleep(random.uniform(0, min(.05, .001 * 2 ** attempt)))
        raise unavailable()

    def acquire(self) -> None:
        try:
            admitted = self._reserve(False)
        except Exception:
            raise unavailable() from None
        if not admitted:
            raise HTTPException(429, "共享实时订阅数已达上限", headers={"Retry-After": "3"})

    async def ensure(self) -> bool:
        if self.refreshed is None or clock() - self.refreshed >= TTL:
            return False
        if clock() - self.refreshed < RENEW:
            return True
        try:
            return await run_in_threadpool(self._reserve, True) and clock() - self.refreshed < TTL
        except Exception:
            return False

    def release(self) -> None:
        if self.refreshed is None:
            return
        self.refreshed = None
        try:
            with self.client.pipeline() as pipe:
                for key in self.keys:
                    pipe.zrem(key, self.token)
                pipe.execute()
        except Exception:
            # Cleanup is best effort. Expired scores never count towards admission.
            pass

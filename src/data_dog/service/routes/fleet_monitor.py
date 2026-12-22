"""Read-only live view, event-time aggregates and durable warning inbox."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Literal

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, select, union_all
from sqlalchemy.sql.selectable import CompoundSelect, Select
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from ...storage.db import session_scope
from ...storage.models import FleetDevice, FleetMinute, FleetMonitor, FleetWarning
from ..deps import require_tenant
from ..fleet import describe, get_device
from ..fleet_monitor import (
    SIGNALS,
    describe_monitor,
    device_monitor,
    public_warning,
    unread_warning,
)
from ..fleet_risk import risk_page
from ..fleet_stream import POLL_SECONDS, Snapshot, Subscription, stream_hub
from ..fleet_stream_limits import Lease, make_lease, unavailable
from .fleet import _summary

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])


@router.get("/monitor")
def fleet_quality(tenant: str = Depends(require_tenant), source: str = "",
                  offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    with session_scope(tenant_id=tenant) as s:
        d, m = FleetDevice, FleetMonitor
        query = (s.query(d, m).outerjoin(m, and_(m.tenant_id == d.tenant_id,
                                                 m.device_id == d.device_id))
                 .filter(d.tenant_id == tenant))
        if source:
            query = query.filter(d.source == source)
        rows = query.order_by(d.device_id).offset(offset).limit(limit)
        return {"ok": True, "total": query.count(),
                "items": [{"device": describe(device),
                           "monitor": describe_monitor(device, checkpoint)}
                          for device, checkpoint in rows]}


@router.get("/monitor/risks")
def risks(tenant: str = Depends(require_tenant), source: Literal["simulation", "live"] = "simulation",
          days: int = Query(7, ge=1, le=90), offset: int = Query(0, ge=0),
          limit: int = Query(10, ge=1, le=50)):
    with session_scope(tenant_id=tenant) as s:
        return risk_page(s, tenant, source, time.time(), days, offset, limit)


@router.get("/warnings")
def warnings(tenant: str = Depends(require_tenant), source: str = "", device_id: str = "",
             state: Literal["", "active", "recovered", "historical"] = "",
             unread: bool = False, offset: int = Query(0, ge=0),
             limit: int = Query(30, ge=1, le=100)):
    with session_scope(tenant_id=tenant) as s:
        w = FleetWarning
        query = s.query(w).filter(w.tenant_id == tenant)
        if source in ("simulation", "live"):
            query = query.filter(w.device_id.startswith("fleet." + source + "."))
        if device_id:
            query = query.filter(w.device_id == device_id)
        if state:
            query = query.filter(w.state == state)
        if unread:
            query = query.filter(unread_warning())
        rows = query.order_by(w.updated.desc(), w.started.desc(), w.warning_id).offset(offset).limit(limit)
        return {"ok": True, "total": query.count(), "items": [public_warning(r) for r in rows]}


@router.post("/warnings/{wid}/ack")
def acknowledge(wid: str, tenant: str = Depends(require_tenant)):
    """Reading a warning never closes a fault, assigns a repair or changes AI labels."""
    with session_scope(tenant_id=tenant) as s:
        w = s.get(FleetWarning, (tenant, wid), with_for_update=True)
        if not w:
            raise HTTPException(404, "预警记录不存在")
        if not w.acknowledged:
            w.acknowledged = time.time()
        return {"ok": True, "warning": public_warning(w)}


@router.get("/devices/{key}/trends")
def trends(key: str, tenant: str = Depends(require_tenant),
           period: Literal["minute", "hour", "day"] = "minute",
           limit: int = Query(60, ge=1, le=180),
           end: int | None = Query(None, ge=-62135596800, le=253402300799)):
    size = {"minute": 60, "hour": 3600, "day": 86400}[period]
    with session_scope(tenant_id=tenant) as s:
        get_device(s, tenant, key)
        m = FleetMinute
        scope = (m.tenant_id == tenant, m.device_id == key)
        if end is None:
            end = s.query(m.minute).filter(*scope).order_by(m.minute.desc()).limit(1).scalar()
        if end is None:
            return {"ok": True, "period": period, "items": []}
        stop = (end // size + 1) * size
        start = stop - size * limit
        query: Select[Any] | CompoundSelect[Any]
        if period == "minute":
            # Already one row per minute. Follow the primary key without regrouping.
            query = (select(m.minute.label("at"), m.samples, m.crossings,
                            *(getattr(m, k) for k in SIGNALS))
                     .where(*scope, m.minute >= start, m.minute < stop)
                     .order_by(m.minute).limit(limit))
        else:
            # Bound each range aggregation to 60 days of minute rows. Keep one
            # statement/snapshot and align splits with UTC buckets, including negatives.
            group = m.minute - ((m.minute % size + size) % size)
            span = 60 * 86400
            parts = [
                select(group.label("at"), func.sum(m.samples).label("samples"),
                       func.sum(m.crossings).label("crossings"),
                       *(func.max(getattr(m, k)).label(k) for k in SIGNALS))
                .where(*scope, m.minute >= left, m.minute < min(left + span, stop))
                .group_by(group)
                for left in range(start, stop, span)
            ]
            combined = union_all(*parts) if len(parts) > 1 else parts[0]
            query = combined.order_by("at")
        rows = s.execute(query)
        return {"ok": True, "period": period, "items": [dict(r._mapping) for r in rows],
                "start": start, "end": stop}


def _packet(tenant: str, key: str, previous: Snapshot | None, refresh: bool) -> Snapshot | None:
    # Never keep a connection, transaction or ORM object alive between network sends.
    with session_scope(tenant_id=tenant) as s:
        d = get_device(s, tenant, key)
        version = (d.revision, d.last_seen, bool(d.enabled))
        if previous and previous.version == version and not refresh:
            return None
        reset = previous is None or previous.version[0] != d.revision
        checkpoint = s.get(FleetMonitor, (tenant, key))
        monitor = device_monitor(s, d)
        joints, frames = [], []
        if (d.enabled and d.channel != "file" and checkpoint is not None
                and checkpoint.revision == d.revision):
            latest = monitor["quality"]["last_event"]
            joints = [j["sample"] for j in checkpoint.snapshot.get("joints", {}).values()
                      if latest is not None and latest - j["time"] <= 5]
            frames = checkpoint.snapshot.get("frames", [])
        health = _summary(s, tenant, d) if refresh or reset or not previous else previous.health
        packet = {"device": describe(d), "monitor": monitor, "health": health}

    def encode(items: list[dict[str, Any]]) -> str:
        ordered = sorted(items, key=lambda item: item["occurred_at"])
        return "data: " + json.dumps({**packet, "items": ordered}, ensure_ascii=False,
                                     allow_nan=False, separators=(",", ":")) + "\n\n"

    initial = encode(joints)
    delta = initial
    if previous and not reset:
        delta = encode([f for f in frames if f["event_id"] not in previous.seen])
    return Snapshot(version, frozenset(f["event_id"] for f in frames), health, initial, delta)


async def _release(subscription: Subscription, lease: Lease | None) -> None:
    if subscription.closed:
        return
    subscription.close()
    if lease is not None:
        with CancelScope(shield=True):
            await run_in_threadpool(lease.release)


class _StreamResponse(StreamingResponse):
    def __init__(self, subscription: Subscription, request: Request, first: str, lease: Lease | None):
        self.subscription = subscription
        self.lease = lease
        super().__init__(self._messages(request, first), media_type="text/event-stream",
                         headers={"Cache-Control": "no-store, no-transform",
                                  "X-Accel-Buffering": "no"})

    async def _messages(self, request: Request, packet: str | None):
        try:
            while not await request.is_disconnected():
                if self.lease is not None and not await self.lease.ensure():
                    return
                if packet is not None:
                    yield packet
                await asyncio.sleep(POLL_SECONDS)
                packet = await self.subscription.poll(_packet)
        finally:
            await _release(self.subscription, self.lease)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # ASGI may cancel during response.start or send, outside the generator.
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _release(self.subscription, self.lease)


@router.get("/devices/{key}/stream")
async def stream(key: str, request: Request, tenant: str = Depends(require_tenant)):
    subscription = stream_hub().subscribe(tenant, key)
    lease = None
    try:
        lease = make_lease(tenant, key)
        if lease is not None:
            await run_in_threadpool(lease.acquire)
        first = await subscription.poll(_packet)
        assert first is not None
        if lease is not None and not await lease.ensure():
            raise unavailable()
        return _StreamResponse(subscription, request, first, lease)
    except BaseException:
        # Preserve 404/429 before headers are sent and release on initial cancellation.
        await _release(subscription, lease)
        raise

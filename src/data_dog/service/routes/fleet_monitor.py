"""Read-only live view, event-time aggregates and durable warning inbox."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func
from starlette.concurrency import run_in_threadpool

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
            end = s.query(func.max(m.minute)).filter(*scope).scalar()
        if end is None:
            return {"ok": True, "period": period, "items": []}
        stop = (end // size + 1) * size
        start = stop - size * limit
        # Round down in SQL. Do not load a month of raw 5 Hz frames into the API.
        group = m.minute - ((m.minute % size + size) % size)
        rows = (s.query(group.label("at"), func.sum(m.samples).label("samples"),
                        func.sum(m.crossings).label("crossings"),
                        *(func.max(getattr(m, k)).label(k) for k in SIGNALS))
                .filter(*scope, m.minute >= start, m.minute < stop)
                .group_by(group).order_by(group))
        return {"ok": True, "period": period, "items": [dict(r._mapping) for r in rows],
                "start": start, "end": stop}


def _packet(tenant: str, key: str, token: tuple[int, float, bool] | None,
            seen: set[str], refresh: bool, health: list[dict[str, Any]] | None):
    # Never keep a connection, transaction or ORM object alive between network sends.
    with session_scope(tenant_id=tenant) as s:
        d = get_device(s, tenant, key)
        version = (d.revision, d.last_seen, bool(d.enabled))
        if token == version and not refresh:
            return version, None
        monitor = device_monitor(s, d)
        items = []
        first = token is None or version[0] != token[0]
        if version != token and d.enabled and d.channel != "file":
            checkpoint = s.get(FleetMonitor, (tenant, key))
            if checkpoint and checkpoint.revision == d.revision:
                if first:
                    latest = monitor["quality"]["last_event"]
                    items = [j["sample"] for j in checkpoint.snapshot.get("joints", {}).values()
                             if latest is not None and latest - j["time"] <= 5]
                else:
                    items = [r for r in checkpoint.snapshot.get("frames", [])
                             if r["event_id"] not in seen]
                items.sort(key=lambda item: item["occurred_at"])
                if first:
                    seen.update(frame["event_id"] for frame in checkpoint.snapshot.get("frames", []))
        if first or health is None:
            health = _summary(s, tenant, d)
        return version, {"device": describe(d), "items": items, "monitor": monitor, "health": health}


@router.get("/devices/{key}/stream")
async def stream(key: str, request: Request, tenant: str = Depends(require_tenant)):
    prior: set[str] = set()
    token, initial = await run_in_threadpool(_packet, tenant, key, None, prior, True, None)

    async def messages():
        last_version = token
        packet = initial
        seen: dict[str, None] = dict.fromkeys(prior)
        last_sent = last_health = time.monotonic()
        health = initial["health"]
        while not await request.is_disconnected():
            if packet is not None:
                health = packet["health"]
                for item in packet["items"]:
                    seen[item["event_id"]] = None
                while len(seen) > 240:
                    seen.pop(next(iter(seen)))
                last_sent = time.monotonic()
                yield "data: " + json.dumps(packet, ensure_ascii=False, allow_nan=False,
                                            separators=(",", ":")) + "\n\n"
            await asyncio.sleep(.5)
            now = time.monotonic()
            refresh_health = now - last_health >= 10
            last_version, packet = await run_in_threadpool(
                _packet, tenant, key, last_version, set(seen), now - last_sent >= 10,
                None if refresh_health else health)
            if refresh_health and packet is not None:
                last_health = now

    return StreamingResponse(messages(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store, no-transform",
                                      "X-Accel-Buffering": "no"})

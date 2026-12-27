"""Device inventory, time-window replay, maintenance and collector status."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from ...alerting.outbox import make_device_ref
from ...data_plane.candidate import _parse_time
from ...maintenance import condition, lifetime
from ...storage import repository as repo
from ...storage.db import get_engine, session_scope
from ...storage.models import FleetDevice, FleetNode, FleetWarning, TelemetryEventRow, WorkOrderRow
from ..deps import require_tenant, require_tenant_and_device
from ..fleet import Profile, describe, device_key, get_device, history, ingest, register
from ..fleet_monitor import CLOCK_TOLERANCE, FRESH_SECONDS, device_monitor, unread_warning
from ..order_access import OrderHeaders, authorize_order, check_participant
from .feedback import lock_alert

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])


class Batch(BaseModel):
    devices: list[Profile] = Field(min_length=1, max_length=100)


class Upload(BaseModel):
    events: list[dict[str, Any]] = Field(min_length=1, max_length=400)


class Order(BaseModel):
    device_id: str = Field(min_length=1, max_length=80)
    component: str = Field(min_length=1, max_length=120)
    event_id: str = Field(default="", max_length=100)
    title: str = Field(min_length=1, max_length=300)
    owner: str = Field(default="", max_length=80)
    urgent: bool = False


class Change(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, str_strip_whitespace=True)
    revision: int
    action: Literal["assign", "repair", "pass", "return"]
    owner: str = Field(default="", max_length=80)
    note: str = Field(min_length=1, max_length=2000)
    failure_hours: float | None = Field(default=None, gt=0, le=1e7, strict=True)
    interval_hours: float | None = Field(default=None, gt=0, le=1e7, strict=True)
    repair_minutes: int | None = Field(default=None, gt=0, le=10_000_000, strict=True)
    repair_cost_fen: int | None = Field(default=None, ge=0, le=1_000_000_000, strict=True)


@router.get("/overview")
def overview(tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        devices = s.query(FleetDevice).filter_by(tenant_id=tenant)
        pending = s.query(WorkOrderRow).filter_by(tenant_id=tenant).filter(
            WorkOrderRow.state != "closed")
        active = s.query(FleetNode).filter_by(tenant_id=tenant).filter(
            FleetNode.heartbeat > time.time() - 30)
        unread = s.query(FleetWarning).filter_by(tenant_id=tenant).filter(unread_warning())
        urgent = unread.filter_by(level="urgent", state="active")
        live_urgent = urgent.join(FleetDevice, and_(
            FleetDevice.tenant_id == FleetWarning.tenant_id,
            FleetDevice.device_id == FleetWarning.device_id,
        )).filter(FleetDevice.source == "live", FleetDevice.channel != "file")
        return {"ok": True, "simulation": devices.filter_by(source="simulation").count(),
                "live": devices.filter_by(source="live").count(),
                "unread": unread.count(),
                "unread_urgent": urgent.count(), "live_urgent": live_urgent.count(),
                "recent": devices.filter(FleetDevice.last_seen > time.time() - 60).count(),
                "pending": pending.count(), "review": pending.filter_by(state="review").count(),
                "urgent": sum(bool(o.details.get("urgent")) for o in pending),
                "nodes": sum(not n.details.get("stopped") for n in active)}


@router.get("/devices")
def inventory(tenant: str = Depends(require_tenant), source: str = "", device_id: str = "",
              limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    with session_scope(tenant_id=tenant) as s:
        q = s.query(FleetDevice).filter_by(tenant_id=tenant)
        if device_id:
            q = q.filter_by(device_id=device_id)
        if source:
            q = q.filter_by(source=source)
        rows = q.order_by(FleetDevice.device_id).offset(offset).limit(limit)
        return {"ok": True, "items": [describe(r) for r in rows], "total": q.count()}


@router.post("/devices")
def configure(batch: Batch, tenant: str = Depends(require_tenant)):
    keys = {device_key(p.source, p.serial) for p in batch.devices}
    if len(keys) != len(batch.devices):
        raise HTTPException(422, "同一环境下的设备编号必须唯一")
    try:
        with session_scope(tenant_id=tenant) as s:
            return {"ok": True, "items": [describe(register(s, tenant, p)) for p in batch.devices]}
    except IntegrityError as exc:
        raise HTTPException(409, "登记冲突，请刷新后重试") from exc


@router.get("/discover")
def discover(tenant: str = Depends(require_tenant)):
    # Passive discovery only. Do not infer live-vs-sim from a serial number.
    with session_scope(tenant_id=tenant) as s:
        t = TelemetryEventRow
        rows = (s.query(t.device_sn, func.max(t.created_at)).filter(t.tenant_id == tenant)
                .group_by(t.device_sn).order_by(func.max(t.created_at).desc()).limit(200))
        known = {key for key, in s.query(FleetDevice.device_id).filter_by(tenant_id=tenant)}
        return {"ok": True, "items": [{"id": key, "last_seen": seen} for key, seen in rows
                                      if key not in known]}


# SQLite has a single writer. Queue simultaneous requests before opening a
# transaction so they do not race for a pooled connection and the file lock.
_sqlite_writer = threading.Lock()


@router.post("/collect")
def collect(payload: Upload, auth: dict[str, Any] = Depends(require_tenant_and_device)):
    tenant = auth["tenant_id"]
    local = get_engine().dialect.name == "sqlite"
    busy = HTTPException(503, "采集库写入繁忙，请按原事件编号重试", headers={"Retry-After": "1"})
    if local and not _sqlite_writer.acquire(timeout=15):
        raise busy
    try:
        with session_scope(tenant_id=tenant) as s:
            return ingest(s, tenant, auth["device_sn"], payload.events, auth=auth)
    except OperationalError as exc:
        if local and isinstance(exc.orig, sqlite3.OperationalError) and (
            getattr(exc.orig, "sqlite_errorcode", 0) & 255 in (5, 6)
            or str(exc.orig) == "database is locked"
        ):
            raise busy from exc
        raise
    finally:
        if local:
            _sqlite_writer.release()


@router.get("/nodes")
def nodes(tenant: str = Depends(require_tenant)):
    now = time.time()
    with session_scope(tenant_id=tenant) as s:
        rows = (s.query(FleetNode).filter_by(tenant_id=tenant)
                .order_by(FleetNode.heartbeat.desc()).limit(200))
        return {"ok": True, "items": [{"id": n.node_id, "heartbeat": n.heartbeat,
                                       "online": not n.details.get("stopped") and now - n.heartbeat < 30,
                                       **n.details} for n in rows]}


def _summary(s: Session, tenant: str, device: FleetDevice) -> list[dict[str, Any]]:
    limits = {name: device.config[name] for name in ("temperature", "current", "torque")
              if device.config.get(name)}
    rows = history(s, tenant, device.device_id, 1800)
    if device.channel != "file":
        # Never turn backfill, a previous configuration or stale telemetry into a live job.
        now = time.time()
        rows = [r for r in rows if r["metrics"].get("_fleet_revision") == device.revision
                and not r["metrics"].get("_fleet_replayed")
                and (dt := _parse_time(r["occurred_at"])) is not None
                and -CLOCK_TOLERANCE <= now - dt.timestamp() <= FRESH_SECONDS]
    return condition(rows, limits)


@router.get("/devices/{key}/history")
def replay(key: str, tenant: str = Depends(require_tenant), before: str = "",
           limit: int = Query(1200, ge=1, le=5000), start: str = "", end: str = "",
           component: str = "", legacy: bool = False):
    with session_scope(tenant_id=tenant) as s:
        device = s.get(FleetDevice, (tenant, key))
        if not device and not legacy:
            raise HTTPException(404, "设备未登记")
        rows = history(s, tenant, key, limit + 1, before, start, end, component)
        cursor = None
        if len(rows) > limit:
            rows = rows[1:]
            r = rows[0]
            cursor = json.dumps([r["occurred_at"], r["event_id"], r["created_day"]])
        return {"ok": True, "device": describe(device) if device else None, "items": rows,
                "before": cursor, "health": _summary(s, tenant, device) if device else [],
                "monitor": device_monitor(s, device) if device else None}


def _public(o: WorkOrderRow) -> dict[str, Any]:
    details = dict(o.details)
    if "notice" in details:
        details["notice"] = {k: details["notice"][k] for k in ("at", "state")}
    return {**details, "id": o.order_id, "device_id": o.device_id, "event_id": o.event_id,
            "component": o.component, "revision": o.revision, "state": o.state,
            "updated": o.updated}


def _create(s: Session, tenant: str, order: Order, *, reuse: bool = True,
            actor: str | None = None) -> WorkOrderRow:
    active = s.query(WorkOrderRow).filter_by(tenant_id=tenant, event_id=order.event_id).filter(
        WorkOrderRow.state != "closed")
    # Legacy device refs may resolve to an inventory ID after registration.
    if not order.event_id:
        active = active.filter_by(device_id=order.device_id, component=order.component)
    pending = active.first()
    if pending:
        if not reuse:
            raise HTTPException(409, "此部件已有工单，请刷新")
        return pending
    now = time.time()
    created: dict[str, Any] = {"action": "create", "at": now, "note": order.title}
    if actor is not None:
        created.update(actor=actor, owner=order.owner)
    row = WorkOrderRow(tenant_id=tenant, order_id=uuid.uuid4().hex, device_id=order.device_id,
                       component=order.component, event_id=order.event_id,
                       state="assigned" if order.owner else "open", updated=now,
                       details={"title": order.title, "owner": order.owner, "urgent": order.urgent,
                                "due": now if order.urgent else now + 86400,
                                "history": [created]})
    s.add(row)
    try:
        s.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "工单已由其他人创建，请刷新") from exc
    return row


@router.post("/devices/{key}/plan")
def plan(key: str, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        items = []
        for entry in _summary(s, tenant, get_device(s, tenant, key)):
            if entry["plan"]:
                order = Order(device_id=key, component=entry["component"],
                              title="、".join(entry["plan"]), urgent=entry["level"] == "urgent")
                items.append(_public(_create(s, tenant, order)))
        return {"ok": True, "items": items}


@router.get("/orders")
def orders(tenant: str = Depends(require_tenant), device_id: str = "", event_id: str = "",
           order_id: str = "",
           offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
    with session_scope(tenant_id=tenant) as s:
        q = s.query(WorkOrderRow).filter_by(tenant_id=tenant)
        if order_id:
            q = q.filter_by(order_id=order_id)
        if device_id:
            q = q.filter_by(device_id=device_id)
        if event_id:
            q = q.filter_by(event_id=event_id)
        return {"ok": True, "total": q.count(), "items": [_public(o) for o in q.order_by(
            WorkOrderRow.updated.desc(), WorkOrderRow.order_id).offset(offset).limit(limit)]}


@router.post("/orders")
def new_order(order: Order, tenant: str = Depends(require_tenant), headers: OrderHeaders = None):
    actor = authorize_order(tenant, headers, "assign" if order.owner else "create", order.owner)
    with session_scope(tenant_id=tenant) as s:
        if order.event_id:
            alert = lock_alert(s, tenant, order.event_id)
            if not alert or alert.state not in ("confirmed", "escalated"):
                raise HTTPException(409, "仅已确认或已升级的告警可创建维修工单")
            if order.component != alert.component_ref:
                raise HTTPException(422, "告警与部件不一致")
            # Resolve the matching device in this tenant; never trust a client-side association.
            devices = s.query(FleetDevice.device_id).filter_by(tenant_id=tenant)
            order.device_id = next((k for k, in devices if make_device_ref(k) == alert.device_ref),
                                   alert.device_ref)
        else:
            get_device(s, tenant, order.device_id)
        return {"ok": True, "order": _public(_create(s, tenant, order, actor=actor))}


@router.post("/orders/{oid}")
def transition(oid: str, change: Change, tenant: str = Depends(require_tenant),
               headers: OrderHeaders = None):
    actor = authorize_order(tenant, headers, change.action,
                            change.owner if change.action == "assign" else "")
    transitions = {("open", "assign"): "assigned", ("assigned", "repair"): "review",
                   ("review", "return"): "assigned", ("review", "pass"): "closed"}
    with session_scope(tenant_id=tenant) as s:
        o = s.get(WorkOrderRow, (tenant, oid))
        if not o:
            raise HTTPException(404, "工单不存在")
        state = transitions.get((o.state, change.action))
        if not state or change.revision != o.revision:
            raise HTTPException(409, "状态或版本已变更，请刷新")
        info = dict(o.details)
        if actor is not None:
            check_participant(actor, change.action, info)
        if change.action == "assign":
            if not change.owner:
                raise HTTPException(422, "请指定负责人")
            info["owner"] = change.owner
        measurements = change.model_dump(include={
            "failure_hours", "interval_hours", "repair_minutes", "repair_cost_fen",
        })
        if change.action == "repair":
            # Each repair submission is a complete replacement, including unknowns.
            info.update(measurements)
        elif any(value is not None for value in measurements.values()):
            raise HTTPException(422, "仅提交维修记录时可填写费用和工时")
        now = time.time()
        entry = {"at": now, "action": change.action, "note": change.note, "owner": info["owner"]}
        if actor is not None:
            entry["actor"] = actor
        if change.action == "repair":
            entry.update(measurements)
        info["history"] = [*info["history"], entry]
        # Match the lock order used by warning review and dispatch.
        alert = lock_alert(s, tenant, o.event_id) if o.event_id and state == "closed" else None
        updated = s.query(WorkOrderRow).filter_by(
            tenant_id=tenant, order_id=oid, revision=change.revision).update(
            {"details": info, "updated": now, "state": state, "revision": change.revision + 1})
        if not updated:
            raise HTTPException(409, "工单已被其他人修改")
        if o.event_id and state == "closed":
            if not alert or alert.component_ref != o.component or alert.state not in (
                "confirmed", "escalated", "recovering", "resolved", "closed"
            ):
                raise HTTPException(409, "关联告警状态已变更，不能复检关闭")
            # An on-call acknowledgement can move the alert to recovering during repair.
            reason = f"维修工单 {oid} 复检通过"
            if alert.state == "recovering":
                repo.set_alert_state(s, tenant_id=tenant, event_id=o.event_id,
                                     to_state="resolved", reason=reason)
            if alert.state != "closed":
                repo.set_alert_state(s, tenant_id=tenant, event_id=o.event_id,
                                     to_state="closed", reason=reason)
                repo.save_feedback(s, tenant_id=tenant, event_id=o.event_id, kind="repaired",
                                   note=change.note)
            repo.ack_deliveries(s, tenant_id=tenant, event_id=o.event_id, at=now)
        s.refresh(o)
        return {"ok": True, "order": _public(o)}


@router.get("/devices/{key}/lifetime")
def remaining(key: str, component: str, age: float = Query(ge=0, le=1e7),
              tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        device = get_device(s, tenant, key)
        q = (s.query(WorkOrderRow.details).join(FleetDevice, (
            (FleetDevice.tenant_id == WorkOrderRow.tenant_id) &
            (FleetDevice.device_id == WorkOrderRow.device_id)))
            .filter(WorkOrderRow.tenant_id == tenant, WorkOrderRow.state == "closed",
                    WorkOrderRow.component == component, FleetDevice.source == device.source)
            .order_by(WorkOrderRow.updated))
        cycles = [float(info["failure_hours"]) for info, in q if info.get("failure_hours")]
    return {"ok": True, **lifetime(cycles, age)}


@router.get("/maintenance/stats")
def repair_stats(source: Literal["simulation", "live"], tenant: str = Depends(require_tenant)):
    """Only closed orders linked to registered devices contribute to these measures."""
    w, d = WorkOrderRow, FleetDevice
    cost = w.details["repair_cost_fen"].as_integer()
    interval = w.details["interval_hours"].as_float()
    failure = or_(interval > 0, w.details["failure_hours"].as_float() > 0)
    minutes = case((failure, w.details["repair_minutes"].as_integer()))
    with session_scope(tenant_id=tenant) as s:
        result = (s.query(
            func.count(w.order_id).label("closed"),
            func.count(cost).label("priced"), func.sum(cost).label("total_fen"),
            func.count(case((failure, 1))).label("failures"),
            func.count(minutes).label("timed"), func.avg(minutes).label("mttr_minutes"),
            func.count(interval).label("intervals"), func.avg(interval).label("mtbf_hours"),
        ).select_from(w).join(d, and_(d.tenant_id == w.tenant_id, d.device_id == w.device_id))
            .filter(w.tenant_id == tenant, d.source == source, w.state == "closed").one())
        return {"ok": True, "source": source, **result._mapping}

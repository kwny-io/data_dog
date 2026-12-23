"""Read-only recommendations. Only a reviewed request may create a work order."""
from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...storage.db import session_scope
from ...storage.models import FleetDevice, FleetSchedule, FleetWarning, WorkOrderRow
from ..deps import require_tenant
from ..fleet import get_device
from ..fleet_monitor import CLOCK_TOLERANCE, FRESH_SECONDS
from .fleet import Order, _create, _public

router = APIRouter(prefix="/v1/fleet/maintenance", tags=["fleet"])
DAY = 86400


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)
    device_id: str = Field(min_length=1, max_length=80)
    component: str = Field(min_length=1, max_length=120)
    revision: int = Field(ge=0)
    due: float = Field(gt=0, le=253402300799)


class Schedule(Target):
    interval_days: int = Field(ge=1, le=3650)
    lead_days: int = Field(ge=0, le=365)
    enabled: StrictBool


class Approval(Target):
    note: str = Field(min_length=1, max_length=300)


def actionable(device: FleetDevice, warning: FleetWarning, now: float) -> bool:
    info = warning.details
    if (not device.enabled or warning.state != "active" or info.get("order_id")
            or info.get("revision") != device.revision or not info.get("peak_event")):
        return False
    if device.channel == "file":
        return device.source == "simulation"
    last = info.get("last")
    return (info.get("replayed") is False and isinstance(last, (float, int))
            and -CLOCK_TOLERANCE <= now - last <= FRESH_SECONDS)


def _item(rule: FleetSchedule, order: WorkOrderRow | None, now: float) -> dict[str, Any]:
    due = rule.due
    if order and order.state == "closed":
        # Read the effective next due date without mutating state on a dashboard GET.
        due = order.updated + DAY * rule.interval_days
    status = ("paused" if not rule.enabled else
              "in_progress" if rule.order_id and (not order or order.state != "closed") else
              "overdue" if now >= due else
              "due_soon" if now + rule.lead_days * DAY >= due else "scheduled")
    return {"device_id": rule.device_id, "component": rule.component, "due": due,
            "interval_days": rule.interval_days, "lead_days": rule.lead_days,
            "revision": rule.revision, "enabled": bool(rule.enabled), "status": status,
            "order_id": rule.order_id}


@router.get("/plans")
def plans(tenant: str = Depends(require_tenant), source: Literal["simulation", "live"] = "simulation",
          offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    now = time.time()
    with session_scope(tenant_id=tenant) as s:
        d, r, o, w = FleetDevice, FleetSchedule, WorkOrderRow, FleetWarning
        rules = (s.query(r, o).join(d, and_(d.tenant_id == r.tenant_id, d.device_id == r.device_id))
                 .outerjoin(o, and_(o.tenant_id == r.tenant_id, o.order_id == r.order_id))
                 .filter(r.tenant_id == tenant, d.source == source))
        schedules = [_item(rule, order, now) for rule, order in rules.yield_per(200)]
        priority = ("overdue", "due_soon", "in_progress", "scheduled", "paused")
        schedules.sort(key=lambda x: (priority.index(x["status"]), x["due"],
                                      x["device_id"], x["component"]))
        suggestions = []
        rows = (s.query(w, d).join(d, and_(d.tenant_id == w.tenant_id, d.device_id == w.device_id))
                .filter(w.tenant_id == tenant, d.source == source, d.enabled == 1, w.state == "active")
                .order_by(w.level == "urgent", w.updated, w.warning_id))
        for warning, device in rows.yield_per(200):
            if actionable(device, warning, now):
                info = warning.details
                suggestions.append({"device_id": device.device_id, "component": warning.component,
                                    "warning_id": warning.warning_id, "peak_event": info["peak_event"],
                                    "level": warning.level, "reason": info.get("reason"),
                                    "signal": warning.signal, "peak": info.get("peak"),
                                    "limit": info.get("limit"), "started": warning.started,
                                    "replay": device.channel == "file"})
        suggestions.reverse()
        return {"ok": True, "source": source, "schedules": schedules[offset:offset + limit],
                "warnings": suggestions[offset:offset + limit], "warning_count": len(suggestions),
                "schedule_count": len(schedules),
                "due_count": sum(x["status"] in ("overdue", "due_soon") for x in schedules)}


def _locked(s: Session, tenant: str, target: Target) -> FleetSchedule | None:
    query = s.query(FleetSchedule).filter_by(
        tenant_id=tenant, device_id=target.device_id, component=target.component)
    if s.get_bind().dialect.name == "sqlite":
        query.update({"revision": FleetSchedule.revision}, synchronize_session=False)
    return query.with_for_update().one_or_none()


def _linked(s: Session, rule: FleetSchedule) -> WorkOrderRow | None:
    return s.get(WorkOrderRow, (rule.tenant_id, rule.order_id)) if rule.order_id else None


@router.post("/schedules")
def save(spec: Schedule, tenant: str = Depends(require_tenant)):
    if spec.lead_days >= spec.interval_days:
        raise HTTPException(422, "提前提醒天数须小于保养周期")
    with session_scope(tenant_id=tenant) as s:
        rule = _locked(s, tenant, spec)
        get_device(s, tenant, spec.device_id)
        if (rule.revision if rule else 0) != spec.revision:
            raise HTTPException(409, "保养计划已变更，请刷新")
        if not rule:
            rule = FleetSchedule(tenant_id=tenant, device_id=spec.device_id, component=spec.component)
            s.add(rule)
        elif _item(rule, _linked(s, rule), time.time())["status"] == "in_progress":
            raise HTTPException(409, "请先完成本次保养复检")
        rule.due, rule.interval_days, rule.lead_days = spec.due, spec.interval_days, spec.lead_days
        rule.enabled, rule.revision, rule.order_id = int(spec.enabled), spec.revision + 1, ""
        try:
            s.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "保养计划已存在，请刷新") from exc
        return {"ok": True, "schedule": _item(rule, None, time.time())}


@router.post("/approve")
def approve(spec: Approval, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        rule = _locked(s, tenant, spec)
        if not rule:
            raise HTTPException(404, "没有此保养计划")
        get_device(s, tenant, spec.device_id)
        now = time.time()
        current = _item(rule, _linked(s, rule), now)
        if (rule.revision != spec.revision or current["due"] != spec.due
                or current["status"] not in ("overdue", "due_soon")):
            raise HTTPException(409, "计划变更、尚未进入提醒期或已经批准")
        if s.query(WorkOrderRow).filter_by(
            tenant_id=tenant, device_id=spec.device_id, component=spec.component,
        ).filter(WorkOrderRow.state != "closed").first():
            raise HTTPException(409, "此部件已有未关闭工单，请先完成复检")
        ticket = _create(s, tenant, Order(device_id=spec.device_id, component=spec.component,
                                          title=f"周期保养 · 每 {rule.interval_days} 天"), reuse=False)
        history = [*ticket.details["history"], {"action": "approve", "at": ticket.updated, "note": spec.note}]
        ticket.details = {**ticket.details, "history": history, "due": spec.due,
                          "schedule_revision": rule.revision}
        rule.revision += 1
        rule.order_id = ticket.order_id
        return {"ok": True, "order": _public(ticket)}

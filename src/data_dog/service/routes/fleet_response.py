"""Operator review of recorded warnings. Never manufacture an AI disposition."""
from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from ... import settings
from ...alerting.outbox import make_device_ref
from ...data_plane.candidate import _parse_time
from ...storage import repository as repo
from ...storage.db import session_scope
from ...storage.models import AlertRow, FleetDevice, FleetWarning, WorkOrderRow
from ..alerting import notify_alert
from ..deps import require_tenant
from ..fleet import get_device
from ..fleet_monitor import FRESH_SECONDS, public_warning
from .feedback import lock_alert
from .fleet import Order, _create, _public

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    from_plan: StrictBool = False
    note: str = Field(min_length=1, max_length=300)
    event_id: str = Field(default="", max_length=80)
    alert_revision: int | None = None
    peak_event: str = Field(min_length=1, max_length=80)


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool
    peak_event: str = Field(min_length=1, max_length=80)
    event_id: str = Field(min_length=1, max_length=80)
    alert_revision: int
    order_id: str = Field(min_length=1, max_length=64)


def _warning(s: Session, tenant: str, wid: str, *, lock: bool = False) -> FleetWarning:
    if lock and s.get_bind().dialect.name == "sqlite":
        s.query(FleetWarning).filter_by(tenant_id=tenant, warning_id=wid).update(
            {"state": FleetWarning.state}, synchronize_session=False)
    row = s.get(FleetWarning, (tenant, wid), with_for_update=lock)
    if not row:
        raise HTTPException(404, "预警记录不存在")
    return row


def _matches(w: FleetWarning, alert: AlertRow) -> bool:
    stamp = _parse_time(alert.detected_at)
    return bool(stamp and w.started - 300 <= stamp.timestamp() <= w.details["last"] + 300
                and alert.device_ref == make_device_ref(w.device_id)
                and alert.component_ref == w.component
                and alert.state in ("confirmed", "escalated"))


def _can_notify(w: FleetWarning, device: FleetDevice, order: WorkOrderRow | None,
                alert: AlertRow | None, deliveries: list[dict[str, Any]]) -> str:
    if not order or not alert:
        return "仅关联已确认或已升级告警的工单可通知值班人"
    if device.source != "live" or device.channel == "file" or w.details.get("replayed"):
        return "仿真、文件或补传数据仅供内部复核"
    if order.state == "closed" or not _matches(w, alert):
        return "工单已关闭或关联告警已变更"
    if not device.enabled or w.details.get("revision") != device.revision:
        return "设备已暂停或配置已变更"
    if (w.state != "active" or w.level != "urgent"
            or not -5 <= time.time() - w.details["last"] <= FRESH_SECONDS):
        return "仅当前仍在触发的紧急预警允许派发"
    if deliveries:
        return "已有通知台账，请按原投递流程处理"
    if order.details.get("notice", {}).get("state") in ("sending", "unknown", "sent"):
        return "已发起过投递，请先核对通知台账"
    if not settings.notify_enabled():
        return "未启用外部通知"
    return ""


@router.get("/warnings/{wid}/review")
def review(wid: str, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        w = _warning(s, tenant, wid)
        device = get_device(s, tenant, w.device_id)
        oid = w.details.get("order_id")
        order = s.get(WorkOrderRow, (tenant, oid)) if oid else None
        event = order.event_id if order else ""
        alert = s.get(AlertRow, (tenant, event)) if event else None
        deliveries = repo.list_deliveries(s, tenant_id=tenant, event_id=event) if event else []
        options = []
        if not order:
            rows = (s.query(AlertRow).filter_by(tenant_id=tenant,
                                                device_ref=make_device_ref(w.device_id),
                                                component_ref=w.component)
                    .filter(AlertRow.state.in_(["confirmed", "escalated"]))
                    .order_by(AlertRow.updated_at.desc()).yield_per(100))
            for row in rows:
                if _matches(w, row):
                    options.append({"id": row.event_id, "summary": row.summary,
                                    "at": row.detected_at, "revision": row.event_revision})
                    if len(options) == 100:
                        break
        return {"ok": True, "warning": public_warning(w), "options": options,
                "order": _public(order) if order else None,
                "alert_revision": alert.event_revision if alert else None,
                "blocked": _can_notify(w, device, order, alert, deliveries),
                "deliveries": [{"level": row["level"], "channel": row["channel"],
                                "attempts": row["attempts"], "status": row["status"],
                                "error": bool(row["last_error"])} for row in deliveries]}


@router.post("/warnings/{wid}/order")
def open_ticket(wid: str, decision: Review, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        w = _warning(s, tenant, wid, lock=True)
        device = get_device(s, tenant, w.device_id)
        if decision.from_plan:
            from .fleet_planning import actionable
            if not actionable(device, w, time.time()):
                raise HTTPException(409, "预警已恢复、过期或配置已变更，请刷新维护建议")
        if w.details.get("order_id"):
            raise HTTPException(409, "预警已关联工单，请刷新查看")
        if decision.peak_event != w.details["peak_event"]:
            raise HTTPException(409, "峰值证据已更新，请重新核对")
        if decision.event_id:
            alert = lock_alert(s, tenant, decision.event_id)
            if (not alert or decision.alert_revision != alert.event_revision
                    or not _matches(w, alert)):
                raise HTTPException(409, "告警与当前预警不匹配或已变更")
        title = f"{w.details['reason']} · {w.signal} {w.details['peak']:g}"
        order = _create(s, tenant, Order(device_id=w.device_id, component=w.component,
                                         event_id=decision.event_id, title=title,
                                         urgent=w.level == "urgent"))
        if order.device_id != w.device_id or order.component != w.component:
            raise HTTPException(409, "工单归属不一致，请人工核对")
        now = time.time()
        info = dict(order.details)
        if w.level == "urgent":
            info.update(urgent=True, due=min(info["due"], now))
        trace = {"action": "warning", "at": now, "note": decision.note,
                 "warning_id": wid, "peak_event": decision.peak_event,
                 "start": w.started, "peak": w.details["peak"], "signal": w.signal}
        info["history"] = [*info["history"], trace]
        # An existing open order may have been assigned while its link was reviewed.
        changed = s.query(WorkOrderRow).filter_by(
            tenant_id=tenant, order_id=order.order_id, revision=order.revision
        ).update({"revision": order.revision + 1, "details": info, "updated": now})
        if not changed:
            raise HTTPException(409, "工单已变更，请刷新")
        w.details = {**w.details, "order_id": order.order_id, "event_id": order.event_id}
        w.acknowledged = w.acknowledged or now
        s.refresh(order)
        return {"ok": True, "order": _public(order)}


@router.post("/warnings/{wid}/notify")
def dispatch(wid: str, request: Dispatch, tenant: str = Depends(require_tenant)):
    if not request.confirm:
        raise HTTPException(422, "请明确确认外部通知")
    token = uuid.uuid4().hex
    with session_scope(tenant_id=tenant) as s:
        w = _warning(s, tenant, wid, lock=True)
        if (request.peak_event != w.details["peak_event"] or
                request.order_id != w.details.get("order_id") or
                request.event_id != w.details.get("event_id")):
            raise HTTPException(409, "预警关联已变化")
        device = get_device(s, tenant, w.device_id)
        alert = lock_alert(s, tenant, request.event_id)
        if not alert or alert.event_revision != request.alert_revision:
            raise HTTPException(409, "告警版本已变更")
        order = s.get(WorkOrderRow, (tenant, request.order_id), with_for_update=True)
        if (not order or order.event_id != request.event_id or order.device_id != device.device_id
                or order.component != w.component):
            raise HTTPException(409, "工单与告警不匹配")
        blocked = _can_notify(w, device, order, alert,
                              repo.list_deliveries(s, tenant_id=tenant, event_id=request.event_id))
        if blocked:
            raise HTTPException(409, blocked)
        # Reserve the single external action on the shared order before network I/O.
        order.details = {**order.details, "notice": {"token": token, "state": "sending",
                                                      "at": time.time()}}
        order.revision += 1
    try:
        outcome = notify_alert(tenant, request.event_id)
        reason = outcome.get("reason")
        state = ("sent" if outcome.get("dispatched") else
                 reason if reason in ("disabled", "no_oncall", "no_alert") else "failed")
    except Exception:
        # The remote service may have accepted the request. Do not automatically repeat it.
        state = "unknown"
    with session_scope(tenant_id=tenant) as s:
        _warning(s, tenant, wid, lock=True)
        order = s.get(WorkOrderRow, (tenant, request.order_id), with_for_update=True)
        if order and order.details.get("notice", {}).get("token") == token:
            order.details = {**order.details, "notice": {"state": state, "at": time.time()}}
            order.revision += 1
            if order.state == "closed":
                repo.ack_deliveries(s, tenant_id=tenant, event_id=order.event_id, at=time.time())
    return {"ok": True, "dispatched": state == "sent", "state": state}

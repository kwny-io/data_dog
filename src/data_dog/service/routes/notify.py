"""Tenant-scoped on-call schedules, delivery history and acknowledgement."""
from __future__ import annotations

import re
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ... import settings
from ...alerting.escalation import EscalationEngine
from ...alerting.oncall import RotaEntry, current_oncall, make_rota_id, rows_to_entries
from ...storage import repository as repo
from ...storage.db import session_scope
from ...storage.models import AlertDeliveryRow, OncallRotaRow
from ..deps import require_tenant
from ..notify_access import notify_write
from ..order_access import OrderHeaders

router = APIRouter()
_MAX_EPOCH = 253402300799  # Last whole second of year 9999 UTC. Reject milliseconds.
_ROTA_FIELDS = ("rota_id", "domain", "level", "assignee", "start_at", "end_at", "channel")
_EVENT = re.compile(r"[\w.:~-]{1,80}")


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)

    domain: str = Field(default="*", max_length=120, pattern=r"^(\*|[\w.-]+)$")
    # current_oncall only resolves levels 1 through 6.
    level: int = Field(default=1, strict=True, ge=1, le=6)
    assignee: str = Field(min_length=1, max_length=120, pattern=r"^[\w .@+-]+$")
    start_at: float = Field(strict=True, ge=0, le=_MAX_EPOCH)
    end_at: float = Field(strict=True, ge=0, le=_MAX_EPOCH)
    channel: Literal["webhook", "im", "email"] = "webhook"
    target: str = Field(default="", max_length=400, pattern=r"^[^\x00-\x1f\x7f]*$")


def _public_rota(row: RotaEntry | OncallRotaRow) -> dict[str, Any]:
    return {key: getattr(row, key) for key in _ROTA_FIELDS}


@router.post("/v1/alerts/{event_id}/ack", tags=["notify"])
def ack_alert(
    event_id: str,
    tenant: str = Depends(require_tenant),
    headers: OrderHeaders = None,
) -> dict[str, Any]:
    """确认本租户告警的待处理投递。重复确认返回 acked=0。"""
    with notify_write(tenant, headers, "alert.ack") as operation:
        if not _EVENT.fullmatch(event_id):
            raise HTTPException(422, "告警编号无效")
        operation.resource_id = event_id
        with session_scope(tenant_id=tenant) as s:
            if repo.get_alert(s, event_id, tenant_id=tenant) is None:
                raise HTTPException(404, "告警不存在")
        operation.acked = EscalationEngine().ack(tenant_id=tenant, event_id=event_id)
        return {"ok": True, "event_id": event_id, "acked": operation.acked}


@router.get("/v1/oncall", tags=["notify"])
def get_oncall(
    tenant: str = Depends(require_tenant),
    domain: str | None = None,
    at: float | None = None,
) -> dict[str, Any]:
    """以服务器时间解析当前值班人，兼容以 epoch 秒指定查询时刻。"""
    now = at if at is not None else time.time()
    if not 0 <= now <= _MAX_EPOCH:
        raise HTTPException(422, "查询时刻须为有效 epoch 秒")
    if domain is not None and not re.fullmatch(r"\*|[\w.-]{1,120}", domain):
        raise HTTPException(422, "值班领域无效")
    with session_scope(tenant_id=tenant) as s:
        entries = rows_to_entries(repo.list_rota(s, tenant_id=tenant))
    # Domain-filtered results still resolve the global fallback as dispatch does.
    resolved = current_oncall(entries, domain=domain, at=now)
    maximum = min(6, settings.notify_max_level())
    if resolved and resolved.level > maximum:
        resolved = None
    items = [_public_rota(e) for e in entries if domain is None or e.domain == domain]
    return {"ok": True, "count": len(items), "items": items,
            "delivery_enabled": settings.notify_enabled(),
            "default_im_configured": bool(settings.im_webhook_url().strip()),
            "max_level": maximum,
            "resolved": _public_rota(resolved) if resolved else None}


def _save_schedule(
    tenant: str, rota_id: str, schedule: Schedule, protected: bool,
) -> dict[str, Any]:
    with session_scope(tenant_id=tenant) as s:
        row = s.get(OncallRotaRow, (tenant, rota_id), with_for_update=True)
        if row is None:
            # A competing insert must produce a conflict, never overwrite a preset.
            row = OncallRotaRow(tenant_id=tenant, rota_id=rota_id, target="",
                                channel="im" if protected else "webhook")
            s.add(row)
        supplied = schedule.model_fields_set
        channel = schedule.channel if "channel" in supplied else row.channel
        if "target" in supplied:
            if protected:
                raise HTTPException(403, "投递地址由服务端管理")
            row.target = schedule.target
        elif row.target and channel != row.channel:
            raise HTTPException(409, "该排班已有预设地址，不能跨渠道复用")
        # Only IM has runtime target resolution (DD_IM_WEBHOOK_URL). Never
        # materialize that credential in a rota row or a delivery record.
        if protected and channel != "im" and not row.target:
            raise HTTPException(422, "此渠道需由服务端预先配置该排班的投递地址")
        row.domain, row.level, row.assignee = schedule.domain, schedule.level, schedule.assignee
        row.start_at, row.end_at, row.channel = schedule.start_at, schedule.end_at, channel
        s.flush()
        return _public_rota(row)


@router.put("/v1/oncall", tags=["notify"])
def put_oncall(
    payload: Annotated[Any, Body()],
    tenant: str = Depends(require_tenant),
    headers: OrderHeaders = None,
) -> dict[str, Any]:
    """同一领域、级别、起始时刻的排班收敛到同一行。省略 target 保留已有地址。"""
    with notify_write(tenant, headers, "oncall.put") as operation:
        protected = operation.actor is not None
        if protected and isinstance(payload, dict) and "target" in payload:
            raise HTTPException(403, "投递地址由服务端管理")
        # Validate here: FastAPI's default model errors can echo a submitted secret.
        try:
            schedule = Schedule.model_validate(payload)
        except ValidationError:
            raise HTTPException(422, "值班领域、级别、人员、时间或渠道无效") from None
        if schedule.end_at <= schedule.start_at:
            raise HTTPException(422, "结束时间须晚于开始时间")
        operation.resource_id = make_rota_id(schedule.domain, schedule.level, schedule.start_at)
        try:
            row = _save_schedule(tenant, operation.resource_id, schedule, protected)
        except IntegrityError:
            raise HTTPException(409, "排班已变更，请刷新后重试") from None
        except SQLAlchemyError:
            # SQLAlchemy exception strings may contain bound parameters.
            raise HTTPException(503, "排班存储暂不可用") from None
        return {"ok": True, "rota": row}


@router.get("/v1/notifications", tags=["notify"])
def list_notifications(
    tenant: str = Depends(require_tenant),
    event_id: str | None = None,
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    newest: bool = False,
) -> dict[str, Any]:
    """按创建时间查询投递记录。默认保留旧顺序，newest=true 时取最新记录。"""
    if event_id is not None and not _EVENT.fullmatch(event_id):
        raise HTTPException(422, "告警编号无效")
    if status is not None and status not in ("pending", "acked", "escalated", "failed"):
        raise HTTPException(422, "通知状态无效")
    d = AlertDeliveryRow
    with session_scope(tenant_id=tenant) as s:
        # Explicit SQL projection keeps targets, receipts and raw errors private.
        q = s.query(
            d.tenant_id, d.delivery_id, d.event_id, d.level, d.domain, d.channel,
            d.assignee, d.status, d.attempts, d.sent_at, d.ack_deadline, d.acked_at,
            d.created_at, (func.coalesce(d.last_error, "") != "").label("has_error"),
        ).filter(d.tenant_id == tenant)
        if event_id is not None:
            q = q.filter(d.event_id == event_id)
        if status is not None:
            q = q.filter(d.status == status)
        order = (d.created_at.desc(), d.delivery_id.desc()) if newest else (d.created_at, d.delivery_id)
        items = [dict(row._mapping) for row in q.order_by(*order).limit(limit)]
    return {"ok": True, "count": len(items), "items": items}

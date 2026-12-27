"""Read-only administrative views behind the management session middleware."""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from ...audit import SYSTEM_TENANT
from ...storage.db import session_scope
from ..admin_reports import audit_page, operations_report, report_dates

router = APIRouter()
_REPORTS = {"admin", "dispatcher", "technician", "reviewer", "viewer"}


def _tenant(request: Request, response: Response, roles: set[str]) -> str:
    response.headers["Cache-Control"] = "private, no-store"
    admin = getattr(request.state, "admin", None)
    if not isinstance(admin, dict) or not admin.get("username"):
        raise HTTPException(401, "请先登录管理端")
    tenant = admin.get("tenant")
    if (admin.get("role") not in roles or not isinstance(tenant, str)
            or not tenant.strip() or tenant.strip() == SYSTEM_TENANT):
        raise HTTPException(403, "无权访问此页面")
    return tenant


def _date(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        day = date.fromisoformat(value)
        if value == day.isoformat() and 2 <= day.year <= 9998:
            return day
    except ValueError:
        pass
    raise HTTPException(422, "请填写有效的日历日期（YYYY-MM-DD）")


@router.get("/v1/admin/audit")
def admin_audit(request: Request, response: Response,
                actor: str = Query("", max_length=160),
                action: str = Query("", max_length=80),
                outcome: Literal["", "allowed", "denied", "error", "other"] = "",
                start: str | None = None, end: str | None = None,
                offset: int = Query(0, ge=0, le=2_147_483_647),
                limit: int = Query(25, ge=1, le=100)):
    tenant = _tenant(request, response, {"admin"})
    first, last = _date(start), _date(end)
    if first and last and first > last:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    try:
        with session_scope(tenant_id=tenant) as session:
            return audit_page(session, tenant, actor=actor.strip(), action=action.strip(),
                              outcome=outcome, start=first, end=last, offset=offset, limit=limit)
    except (SQLAlchemyError, OSError, RuntimeError):
        raise HTTPException(503, "操作日志暂时不可用") from None


@router.get("/v1/admin/reports")
def admin_reports(request: Request, response: Response,
                  period: Literal["day", "week", "month", "range"] = "day",
                  anchor: str | None = None, start: str | None = None, end: str | None = None):
    tenant = _tenant(request, response, _REPORTS)
    if (period == "range" and anchor is not None) or (
        period != "range" and (start is not None or end is not None)
    ):
        raise HTTPException(422, "日期参数与报表周期不符")
    try:
        first, last = report_dates(period, _date(anchor), _date(start), _date(end))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        with session_scope(tenant_id=tenant) as session:
            return operations_report(session, tenant, period, first, last)
    except (SQLAlchemyError, OSError, RuntimeError):
        raise HTTPException(503, "报表数据暂时不可用") from None

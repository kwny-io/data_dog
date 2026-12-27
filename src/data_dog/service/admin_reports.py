"""Tenant-only projections for the administrative audit and calendar reports."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import Integer, case, cast, func
from sqlalchemy.orm import Session

from ..storage.models import AlertRow, AuditLogRow, FleetDevice, FleetWarning, WorkOrderRow

SITE_TIME = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
_ACTOR = re.compile(r"(?:admin:)?[\w][\w.@+-]{0,79}")
_ACTION = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,79}")
_SENSITIVE = re.compile(
    r"(?i)(?:^|[.:_-])(?:sk-|gh[pousr]_|eyJ|bearer|api[_-]?key[._-]|token[._-]|"
    r"password[._-]|secret[._-])|[a-zA-Z0-9]{32,}"
)


def midnight(day: date) -> float:
    return datetime.combine(day, time.min, SITE_TIME).timestamp()


def report_dates(period: str, anchor: date | None, start: date | None,
                 end: date | None) -> tuple[date, date]:
    if period == "range":
        if not start or not end or not 0 <= (end - start).days < 366:
            raise ValueError("自定义区间需选择起止日期，含首尾最多 366 天")
        return start, end
    day = anchor or datetime.now(SITE_TIME).date()
    if period == "week":
        monday = day - timedelta(days=day.weekday())
        return monday, monday + 6 * DAY
    if period == "month":
        return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])
    return day, day


def _public_name(value: str, pattern: re.Pattern[str]) -> str:
    if not value:
        return "—"
    if not pattern.fullmatch(value) or _SENSITIVE.search(value):
        return "已隐藏"
    return value


def audit_page(session: Session, tenant: str, *, actor: str, action: str, outcome: str,
               start: date | None, end: date | None, offset: int, limit: int) -> dict[str, Any]:
    log = AuditLogRow
    # Legacy writers use "ok" for successful operations. Never expose arbitrary outcomes.
    category = case(
        (log.outcome.in_(("allowed", "ok", "success")), "allowed"),
        (log.outcome == "denied", "denied"),
        (log.outcome.in_(("error", "failed")), "error"),
        else_="other",
    )
    conditions = [log.tenant_id == tenant]
    if actor:
        conditions.append(log.actor == actor)
    if action:
        conditions.append(log.action == action)
    if outcome:
        conditions.append(category == outcome)
    if start:
        conditions.append(log.ts >= midnight(start))
    if end:
        conditions.append(log.ts < midnight(end + DAY))
    counts = dict(session.query(category, func.count()).filter(*conditions).group_by(category).all())
    total = sum(counts.values())
    # Do not even select target, reason, detail, addresses, traces or key identifiers.
    rows = (session.query(log.ts, log.actor, log.action, category)
            .filter(*conditions).order_by(log.ts.desc(), log.audit_id)
            .offset(offset).limit(limit))
    items = [{"ts": ts, "actor": _public_name(who, _ACTOR),
              "action": _public_name(what, _ACTION), "outcome": result}
             for ts, who, what, result in rows]
    return {"ok": True, "timezone": "UTC+08:00", "items": items, "counts": counts,
            "total": total, "offset": offset, "limit": limit, "has_more": offset + len(items) < total}


def operations_report(session: Session, tenant: str, period: str,
                      start: date, end: date) -> dict[str, Any]:
    generated = datetime.now(SITE_TIME)
    first, stop = midnight(start), midnight(end + DAY)
    device = FleetDevice
    inventory = {"total": 0, "enabled": 0, "simulation": 0, "live": 0}
    for source, count, enabled in (session.query(device.source, func.count(), func.sum(device.enabled))
                                   .filter(device.tenant_id == tenant).group_by(device.source)):
        inventory["total"] += count
        inventory["enabled"] += int(enabled or 0)
        if source in ("simulation", "live"):
            inventory[source] = count

    # Project only aggregate counts. Each record belongs to exactly one local calendar day.
    series = (
        ("warnings", "urgent", FleetWarning, FleetWarning.started, FleetWarning.level == "urgent"),
        ("alerts", "critical", AlertRow, AlertRow.created_at, AlertRow.severity == "critical"),
        ("orders_updated", "orders_closed", WorkOrderRow, WorkOrderRow.updated,
         WorkOrderRow.state == "closed"),
    )
    totals = {key: 0 for name, subset, *_ in series for key in (name, subset)}
    days = [{"date": (start + i * DAY).isoformat(), **totals}
            for i in range((end - start).days + 1)]
    for name, subset, model, stamp, condition in series:
        elapsed = (stamp - first) / 86400.0
        # SQLite truncates nonnegative reals. PostgreSQL rounds them when cast to integers.
        index = cast(elapsed, Integer) if session.get_bind().dialect.name == "sqlite" else func.floor(elapsed)
        grouped = (session.query(index, func.count(), func.sum(case((condition, 1), else_=0)))
                   .filter(model.tenant_id == tenant, stamp >= first, stamp < stop)
                   .group_by(index))
        for bucket, count, matched in grouped:
            days[int(bucket)][name] = count
            days[int(bucket)][subset] = matched
            totals[name] += count
            totals[subset] += matched
    return {"ok": True, "period": period, "start": start.isoformat(), "end": end.isoformat(),
            "timezone": "UTC+08:00", "generated_at": generated.isoformat(timespec="seconds"),
            "inventory": inventory, "totals": totals, "days": days}

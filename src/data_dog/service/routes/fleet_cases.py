"""Read-only verified repair examples, isolated by registered source and tenant."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_
from sqlalchemy.orm import Session

from ...storage.db import session_scope
from ...storage.models import FleetDevice, WorkOrderRow
from ..deps import require_tenant

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])
SCAN = 1000
Source = Literal["simulation", "live"]


def _history(order: WorkOrderRow) -> list[dict[str, Any]]:
    steps = order.details.get("history", [])
    return steps if isinstance(steps, list) and all(isinstance(e, dict) for e in steps) else []


def _signals(steps: list[dict[str, Any]]) -> list[str]:
    return sorted({e["signal"] for e in steps if e.get("action") == "warning"
                   and e.get("signal") in ("temperature", "current", "torque")})


def _verified(order: WorkOrderRow) -> dict[str, Any] | None:
    steps = _history(order)
    if not steps or steps[-1].get("action") != "pass":
        return None
    # A returned repair is not evidence of a successful intervention.
    last: dict[str, Any] = next(
        (e for e in reversed(steps[:-1]) if e.get("action") in ("repair", "return", "pass")),
        {},
    )
    repair, review = last.get("note"), steps[-1].get("note")
    if last.get("action") != "repair" or not all(
            isinstance(n, str) and n.strip() for n in (repair, review)):
        return None
    return {"id": order.order_id, "device_id": order.device_id, "component": order.component,
            "updated": order.updated, "title": order.details.get("title", ""),
            "repair": repair, "review": review, "signals": _signals(steps)}


def _eligible(s: Session, tenant: str, source: str, target: WorkOrderRow | None = None):
    o, d = WorkOrderRow, FleetDevice
    query = (s.query(o).join(d, and_(o.tenant_id == d.tenant_id, o.device_id == d.device_id))
             .filter(o.tenant_id == tenant, d.source == source, o.state == "closed",
                     o.device_id.startswith(f"fleet.{source}.")))
    if target is not None:
        query = query.filter(o.component == target.component, o.order_id != target.order_id)
    return (query.order_by(o.updated.desc(), o.order_id)
            .limit(SCAN + 1).yield_per(100))


@router.get("/repair-cases")
def repair_cases(source: Source, tenant: str = Depends(require_tenant),
                 q: str = Query("", max_length=100), limit: int = Query(5, ge=1, le=50),
                 offset: int = Query(0, ge=0, le=SCAN)):
    needle = q.strip().casefold()
    items = []
    total = 0
    truncated = False
    with session_scope(tenant_id=tenant) as s:
        for index, order in enumerate(_eligible(s, tenant, source)):
            if index >= SCAN:
                truncated = True
                break
            case = _verified(order)
            if not case or not any(needle in str(case[k]).casefold()
                                   for k in ("id", "title", "device_id", "component", "repair", "review")):
                continue
            if offset <= total < offset + limit:
                items.append(case)
            total += 1
    return {"ok": True, "source": source, "total": total, "items": items, "truncated": truncated}


@router.get("/orders/{oid}/similar-repairs")
def similar_repairs(oid: str, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        target = s.get(WorkOrderRow, (tenant, oid))
        device = s.get(FleetDevice, (tenant, target.device_id)) if target else None
        if (not device or not target or device.source not in ("simulation", "live")
                or not target.device_id.startswith(f"fleet.{device.source}.")):
            raise HTTPException(404, "工单不存在或未关联已登记设备")
        signals = set(_signals(_history(target)))
        items = []
        truncated = False
        for index, order in enumerate(_eligible(s, tenant, device.source, target)):
            if index >= SCAN:
                truncated = True
                break
            if case := _verified(order):
                case["same_device"] = target.device_id == order.device_id
                case["matched"] = sorted(signals.intersection(case["signals"]))
                items.append(case)
        # Stable ties preserve the most recent completed repairs first.
        items.sort(key=lambda row: (len(row["matched"]), row["same_device"]), reverse=True)
        return {"ok": True, "source": device.source, "items": items[:3], "truncated": truncated}

"""Read-only part prognosis using lifecycle evidence and telemetry in the selected scope."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from ...data_plane.candidate import _parse_time
from ...prognostics import BUCKET_S, RECENT, REFERENCE_MIN, drift, recommendations, survival
from ...storage.db import session_scope
from ...storage.models import FleetDevice, PartCycle, TelemetryEventRow
from ..deps import require_tenant
from ..fleet import get_device
from ..fleet_monitor import CLOCK_TOLERANCE, FRESH_SECONDS

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])
LOOKBACK = 4096


def _cohort(s: Session, device: FleetDevice, component: str, current: PartCycle | None,
            now: float) -> dict[str, Any]:
    if current is None:
        return survival([], None)
    c = PartCycle
    q = (s.query(c.hours, c.outcome)
         .join(FleetDevice, and_(FleetDevice.tenant_id == c.tenant_id,
                                 FleetDevice.device_id == c.device_id))
         .filter(c.tenant_id == device.tenant_id, FleetDevice.source == device.source,
                 c.component == component, c.cycle_id != current.cycle_id,
                 c.installed <= now, c.hours > 0,
                 or_(and_(c.outcome == "active", c.ended.is_(None)),
                     and_(c.outcome.in_(["failure", "preventive", "retired"]),
                          c.ended.is_not(None), c.ended >= c.installed, c.ended <= now))))
    if current.serial:
        q = q.filter(c.serial != current.serial)
    return survival(((hours, outcome) for hours, outcome in q.yield_per(500)), current.hours)


def _signals(s: Session, device: FleetDevice, component: str, installed: float | None,
             now: float) -> dict[str, list[tuple[float, dict[str, Any]]]]:
    t = TelemetryEventRow
    q = (s.query(t.occurred_at, t.operating_condition, t.metrics)
         .filter(t.tenant_id == device.tenant_id, t.device_sn == device.device_id,
                 t.component_ref == component))
    if installed is not None:
        start = datetime.fromtimestamp(installed, timezone.utc).isoformat(timespec="microseconds")
        q = q.filter(t.occurred_at >= start)
    groups: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    for stamp, label, metrics in (q.order_by(t.occurred_at.desc(), t.event_id.desc())
                                  .limit(LOOKBACK)):
        if not isinstance(metrics, dict) or metrics.get("_fleet_revision") != device.revision:
            continue
        if device.channel != "file" and metrics.get("_fleet_replayed") != 0:
            continue
        when = _parse_time(stamp)
        if not when:
            continue
        ts = when.timestamp()
        if device.channel != "file" and ts > now + CLOCK_TOLERANCE:
            continue
        if installed is not None and ts < installed:
            continue
        groups.setdefault((label or "").strip() or "unknown", []).append((ts, metrics))
    return groups


@router.get("/devices/{key}/prognostics")
def prognosis(key: str, tenant: str = Depends(require_tenant),
              component: str = Query("", max_length=120), condition: str = Query("", max_length=40)):
    now = time.time()
    with session_scope(tenant_id=tenant) as s:
        device = get_device(s, tenant, key)
        cycles = s.query(PartCycle).filter_by(tenant_id=tenant, device_id=key)
        active = {row.component: row for row in cycles.filter_by(outcome="active")
                  .filter(PartCycle.ended.is_(None), PartCycle.installed <= now)}
        t = TelemetryEventRow
        observed = (s.query(t.component_ref).filter(t.tenant_id == tenant, t.device_sn == key)
                    .order_by(t.occurred_at.desc()).limit(1200))
        components = sorted(active) + sorted({name for name, in observed} - active.keys())
        part = component or next(iter(components), "")
        if not part:
            return {"ok": True, "components": [], "result": None}
        if part not in components:
            raise HTTPException(404, "该设备没有此部件的在用周期或近期记录，请重新选择")
        current = active.get(part)
        # Do not concatenate readings from previous installations when a part has been removed.
        removed = current is None and cycles.filter_by(component=part).first() is not None
        groups = {} if removed else _signals(
            s, device, part, current.installed if current else None, now)
        selected = condition or next(iter(groups), "unknown")
        samples = groups.get(selected, [])
        labelled = selected.casefold() not in {"unknown", "none", "null", "未标注", "未知"}
        limits = {k: device.config[k] for k in ("temperature", "current", "torque")
                  if device.config.get(k)}
        signals = drift(samples, limits)
        for r in signals:
            # A stale secondary channel must not trigger a recommendation on a fresh primary one.
            r["historical_shift"] = bool(labelled and current and r["status"] == "drift")
            if (not labelled or current is None or not device.enabled or device.channel == "file"
                    or now - r["last"] > FRESH_SECONDS):
                r["status"] = "reference" if r["baseline"] is not None else "unknown"
        recent = bool(samples and device.enabled and device.channel != "file"
                      and now - samples[0][0] <= FRESH_SECONDS)
        life = _cohort(s, device, part, current, now)
        advice = recommendations(signals, life, labelled=labelled, recent=recent,
                                 installed=current is not None)
        if any(r["historical_shift"] and r["status"] == "reference" for r in signals):
            advice.append("历史窗口出现持续偏高，请在回放中核对负载、温度和维护记录。")
        if removed:
            advice.insert(0, "此前部件周期已结束，请登记新部件后重新积累基线。")
        return {
            "ok": True, "components": components,
            "result": {
                "component": part, "condition": selected, "conditions": list(groups),
                "labelled": labelled, "recent": recent, "at": samples[0][0] if samples else None,
                "cycle_id": current.cycle_id if current else None,
                "serial": current.serial if current else None,
                "installed": current.installed if current else None,
                "meter_recorded": current.details.get("last_at", current.updated) if current else None,
                "life": life, "signals": signals, "advice": advice,
                "bucket_seconds": BUCKET_S, "reference_min": REFERENCE_MIN,
                "recent_min": RECENT, "lookback": LOOKBACK,
            },
        }

"""Bounded warning review by source. Ranking does not diagnose a fault."""
from __future__ import annotations

from collections import defaultdict
from itertools import pairwise
from typing import Any

from sqlalchemy import and_
from sqlalchemy.orm import Session

from ..storage.models import FleetDevice, FleetWarning
from .fleet_monitor import CLOCK_TOLERANCE, FRESH_SECONDS

SCAN_LIMIT = 10000


def _mode(device: FleetDevice, warning: FleetWarning, now: float) -> str:
    data = warning.details
    if warning.state == "historical" or data.get("revision") != device.revision:
        return "archive"
    if device.channel == "file" or data.get("replayed"):
        return "replay"
    if warning.state == "recovered":
        return "recovered"
    last = data.get("last")
    if (warning.state == "active" and device.enabled and data.get("replayed") is False
            and isinstance(last, (int, float)) and -CLOCK_TOLERANCE <= now - last <= FRESH_SECONDS):
        return "live"
    return "stale"


def _priority(clue: dict[str, Any]) -> tuple:
    return (clue["mode"] == "live", clue["repeats"], clue["level"] == "urgent",
            clue["combined"], clue["start"], clue["warning_id"])


def _summarize(device: FleetDevice, warnings: list[FleetWarning], now: float) -> dict[str, Any]:
    active = live_urgent = urgent = replay = 0
    groups: dict[tuple[str, str, str], list[tuple[FleetWarning, str]]] = defaultdict(list)
    for w in warnings:
        mode = _mode(device, w, now)
        active += int(mode == "live")
        live_urgent += int(mode == "live" and w.level == "urgent")
        urgent += int(w.level == "urgent")
        replay += int(mode == "replay")
        # Never chain an archived configuration or a replay into an online recurrence.
        series = mode if mode in {"archive", "replay"} else "online"
        groups[w.component, w.signal, series].append((w, mode))

    clues: list[dict[str, Any]] = []
    for (component, signal, series), entries in groups.items():
        entries.sort(key=lambda item: (item[0].started, item[0].warning_id))
        repeats = 0
        if series != "archive":
            for (before, _), (after, _) in pairwise(entries):
                recovered = before.details.get("recovered")
                if (before.state == "recovered" and isinstance(recovered, (int, float))
                        and before.started <= recovered <= after.started
                        and before.started < after.started):
                    repeats += 1
        latest, mode = entries[-1]
        data = latest.details
        clues.append({"component": component, "signal": signal, "mode": mode,
                      "repeats": repeats, "warning_id": latest.warning_id,
                      "start": latest.started, "level": latest.level, "state": latest.state,
                      "combined": bool(data.get("combined")), "peak": data.get("peak"),
                      "limit": data.get("limit"), "count": data.get("count"),
                      "peak_event": data.get("peak_event")})
    clues.sort(key=_priority, reverse=True)
    return {"device_id": device.device_id, "serial": device.serial,
            "name": device.config.get("name", ""), "total": len(warnings),
            "live": active, "live_urgent": live_urgent, "urgent": urgent, "replay": replay,
            "repeats": sum(c["repeats"] for c in clues),
            "repeated_groups": sum(c["repeats"] > 0 for c in clues),
            "last_update": max(w.updated for w in warnings), "clues": clues[:3]}


def risk_page(s: Session, tenant: str, source: str, now: float,
              days: int, offset: int, limit: int) -> dict[str, Any]:
    d, w = FleetDevice, FleetWarning
    cutoff = now - days * 86400
    query = (s.query(d, w).join(w, and_(w.tenant_id == d.tenant_id, w.device_id == d.device_id))
             .filter(d.tenant_id == tenant, w.tenant_id == tenant, d.source == source,
                     d.device_id.startswith(f"fleet.{source}."), w.updated >= cutoff,
                     w.updated <= now)
             .order_by(w.updated.desc(), w.started.desc(), w.warning_id)
             .limit(SCAN_LIMIT + 1))
    groups: dict[FleetDevice, list[FleetWarning]] = defaultdict(list)
    truncated = False
    for index, (device, warning) in enumerate(query):
        if index == SCAN_LIMIT:
            truncated = True
            break
        groups[device].append(warning)
    items = [_summarize(d, warnings, now) for d, warnings in groups.items()]
    items.sort(key=lambda row: (-row["live_urgent"], -row["live"], -row["repeats"],
                                -row["urgent"], -row["last_update"], row["device_id"]))
    return {"ok": True, "source": source, "total": len(items), "truncated": truncated,
            "start": cutoff, "end": now, "items": items[offset:offset + limit]}

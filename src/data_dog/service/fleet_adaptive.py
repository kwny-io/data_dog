"""Read-only, condition-specific reference bands from independently reviewed telemetry."""
from __future__ import annotations

import math
from bisect import bisect_left
from statistics import median
from typing import Any

from sqlalchemy.orm import Session

from ..prognostics import BUCKET_S, MIN_SHIFT, RECENT, REFERENCE_MAX, REFERENCE_MIN
from ..storage.models import FleetDevice, FleetLabel


def _intervals(s: Session, device: FleetDevice, component: str, start: float, end: float):
    label = FleetLabel
    # Current non-withdrawn labels must be disjoint. Fail closed on legacy overlaps.
    return (s.query(label.started, label.ended, label.kind)
            .filter(label.tenant_id == device.tenant_id, label.device_id == device.device_id,
                    label.component == component, label.kind != "withdrawn",
                    label.started <= end, label.ended > start)
            .order_by(label.started).yield_per(256))


def adaptive_limits(s: Session, device: FleetDevice, component: str,
                    samples: list[tuple[float, dict[str, Any]]], limits: dict[str, float],
                    labelled: bool) -> list[dict[str, Any]]:
    """Use the same pre-filtered revision, cycle, axis and condition as the drift panel."""
    series: dict[str, dict[int, dict[float, float]]] = {name: {} for name in MIN_SHIFT}
    blocked: set[int] = set()
    stamps = sorted({ts for ts, _ in samples})
    normal: set[float] = set()
    reason = None if labelled else "unknown_condition"
    if labelled and stamps:
        previous = -math.inf
        for left, right, kind in _intervals(s, device, component, stamps[0], stamps[-1]):
            if left < previous or right <= left:
                reason = "conflict"
                normal.clear()
                break
            previous = right
            if kind == "normal":
                normal.update(stamps[bisect_left(stamps, left):bisect_left(stamps, right)])
    for ts, metrics in samples:
        window = int(ts // BUCKET_S)
        for name, windows in series.items():
            value = metrics.get(name)
            if value is None or type(value) not in (float, int) or not math.isfinite(value):
                continue
            magnitude = float(value if name == "temperature" else abs(value))
            if name in limits and magnitude >= limits[name]:
                blocked.add(window)
            windows.setdefault(window, {})[ts] = magnitude

    rows = []
    for name, windows in series.items():
        limit = limits.get(name)
        # Hold out the latest observed windows even when they are labelled normal.
        reference = [windows[k] for k in sorted(windows)[:-RECENT]
                     if k not in blocked and normal.issuperset(windows[k])][-REFERENCE_MAX:]
        result: dict[str, Any] = {
            "signal": name, "limit": limit, "status": reason or "insufficient",
            "windows": len(reference), "samples": sum(map(len, reference)),
            "baseline": None, "suggested": None,
        }
        if len(reference) >= REFERENCE_MIN:
            points = [median(group.values()) for group in reference]
            baseline = median(points)
            mad = median(abs(point - baseline) for point in points)
            band = baseline + max(MIN_SHIFT[name], 3 * 1.4826 * mad)
            result.update(baseline=baseline, status="unconfigured")
            if limit is not None:
                result.update(suggested=min(band, limit),
                              status="capped" if band >= limit else "suggested")
        rows.append(result)
    return rows

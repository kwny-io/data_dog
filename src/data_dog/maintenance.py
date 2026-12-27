"""Condition monitoring and conditional remaining service life using recorded failures."""
from __future__ import annotations

import math
from statistics import mean, median
from typing import Any, TypedDict

from .data_plane.forecast import forecast_to_threshold, series_from_rows


def lifetime(cycles: list[float], age: float) -> dict[str, Any]:
    """Empirical distribution of T-age | T>age. Input order is failure recording order."""
    valid = [v for v in cycles if v > 0 and math.isfinite(v)]
    remaining = sorted(t - age for t in valid if t > age)
    out: dict[str, Any] = {"eligible": len(remaining), "cycles": len(valid),
                           "age": age, "median_h": None, "minimum": 5,
                           "mae_h": None, "validation_count": 0}
    if len(remaining) < 5:
        return out
    # Each backtest only observes service lives completed before the held-out one.
    past: list[float] = []
    errors = []
    for t in valid:
        if t <= age:
            continue
        if len(past) >= 5:
            errors.append(abs(t - age - median(past)))
        past.append(t - age)
    out.update(median_h=round(median(remaining), 2),
               p10_h=round(remaining[int(.1 * (len(remaining) - 1))], 2),
               p90_h=round(remaining[math.ceil(.9 * (len(remaining) - 1))], 2),
               validation_count=len(errors), mae_h=round(mean(errors), 2) if errors else None)
    return out


class _Metric(TypedDict):
    value: float
    limit: float
    eta_h: float | None
    over: bool
    time: float
    samples: int


def condition(rows: list[dict[str, Any]], limits: dict[str, float]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["component_ref"], []).append(row)
    result = []
    for part, batch in groups.items():
        metrics: dict[str, _Metric] = {}
        warnings = []
        penalties = []
        for name, threshold in limits.items():
            points = sorted(dict(series_from_rows(batch, name)).items())[-120:]
            if not points:
                continue
            if name != "temperature":
                points = [(t, abs(v)) for t, v in points]
            fc = forecast_to_threshold(points, threshold, signal=name, horizon_hours=24)
            value = points[-1][1]
            ratio = value / threshold
            hot = ratio >= 1
            rising = fc.eta_hours is not None
            if hot or rising:
                warnings.append(name)
            penalties.append(min(1, max(0, (ratio - .70) / .30)) * 65 + (15 if rising else 0))
            metrics[name] = {"value": value, "limit": threshold, "eta_h": fc.eta_hours,
                             "over": hot, "time": points[-1][0], "samples": len(points)}
        if not penalties:
            continue
        # A single older reading on another channel must not qualify as a simultaneous fault.
        newest = max(m["time"] for m in metrics.values())
        warnings = [name for name in warnings if newest - metrics[name]["time"] <= 5]
        combined = len(warnings) > 1
        severe = any(metrics[n]["over"] for n in warnings) or combined
        level = "urgent" if severe else "watch" if warnings else "normal"
        plan = []
        if "temperature" in warnings:
            plan.append("复核温升曲线、风道与散热记录")
        if "current" in warnings or "torque" in warnings:
            plan.append("复核负载、传动阻力和电机记录")
        result.append({"component": part, "metrics": metrics, "level": level,
                       "combined": combined, "signals": warnings,
                       "score": max(0, round(100 - max(penalties) - (15 if combined else 0))),
                       "plan": plan, "due_hours": 0 if severe else 24 if warnings else None})
    return sorted(result, key=lambda r: ({"urgent": 0, "watch": 1, "normal": 2}[r["level"]],
                                         r["score"], r["component"]))

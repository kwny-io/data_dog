"""Walk forward through immutable part-history entries, never current profile fields."""
from __future__ import annotations

import math
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from statistics import fmean
from typing import Any

from .prognostics import part_profile, survival

Position = Callable[[str, str], str]
Stratum = tuple[str, str, str]
OPEN = {"install", "reading"}


@dataclass(frozen=True)
class Observation:
    recorded: float
    at: float
    hours: float
    action: str
    group: Stratum


def _entries(component: str, history: Any, position: Position) -> list[Observation]:
    entries: list[Observation] = []
    if not isinstance(history, list):
        return entries
    for entry in history:
        if not isinstance(entry, dict):
            continue
        at, stamp, hours = entry.get("at"), entry.get("recorded"), entry.get("hours")
        if at is None or stamp is None or hours is None:
            continue
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (at, stamp, hours)):
            continue
        if not 0 < at <= stamp or hours < 0:
            continue
        profile = part_profile(entry)
        axis = position(component, profile["axis_convention"])
        duty = profile["load_class"]
        group = (axis, profile["part_model"], "" if duty == "unknown" else duty)
        entries.append(Observation(stamp, at, hours, entry.get("action", ""), group))
    return sorted(entries, key=lambda obs: obs.recorded)


@dataclass
class Trial:
    row: dict[str, Any]
    serial: str
    point: Observation
    observations: Counter[tuple[float, str]] = field(default_factory=Counter)

    def score(self) -> float | None:
        result = survival(self.observations.elements(), self.point.hours)
        median = result["median_h"]
        self.row.update(eligible=result["eligible"], eligible_failures=result["eligible_failures"],
                        predicted_h=median)
        if median is None:
            self.row["status"] = ("insufficient" if result["eligible"] < result["minimum"]
                                  or result["eligible_failures"] < result["min_failures"]
                                  else "unidentified")
            return None
        self.row["status"] = "scored"
        error = median - self.row["actual_h"]
        self.row["error_h"] = round(error, 3)
        return error


def evaluate(targets: Iterable[Any], peers: Iterable[Any], position: Position) -> dict[str, Any]:
    """Use one origin per failure and the last strictly earlier snapshot for every peer."""
    items: list[dict[str, Any]] = []
    trials: list[Trial] = []
    for target in targets:
        row: dict[str, Any] = {
            "cycle_id": target.cycle_id, "component": target.component, "ended": target.ended,
            "status": "no_snapshot", "cutoff": None, "age_h": None, "actual_h": None,
            "predicted_h": None, "error_h": None, "eligible": 0, "eligible_failures": 0,
        }
        items.append(row)
        for entry in _entries(target.component, target.details.get("history"), position):
            if entry.recorded >= target.ended:
                break
            if entry.action not in OPEN or entry.at < target.installed:
                continue
            if not all(entry.group):
                row["status"] = "incomplete"
                continue
            if entry.hours > target.hours:
                row["status"] = "invalid_meter"
                break
            axis, model, load = entry.group
            row.update(cutoff=entry.recorded, age_h=entry.hours, axis=axis, part_model=model,
                       load_class=load, actual_h=round(target.hours - entry.hours, 3))
            trials.append(Trial(row, target.serial, entry))
            break

    if trials:
        for cycle_id, serial, component, history in peers:
            entries = _entries(component, history, position)
            times = [entry.recorded for entry in entries]
            for trial in trials:
                if cycle_id == trial.row["cycle_id"] or (serial and serial == trial.serial):
                    continue
                i = bisect_left(times, trial.point.recorded) - 1
                if i < 0:
                    continue
                sample = entries[i]
                if sample.group != trial.point.group or sample.hours <= 0:
                    continue
                outcome = "active" if sample.action in OPEN else sample.action
                if outcome in ("active", "failure", "preventive", "retired"):
                    trial.observations[sample.hours, outcome] += 1

    errors = [error for trial in trials if (error := trial.score()) is not None]
    return {
        "items": items, "total": len(items), "scored": len(errors),
        "mae_h": round(fmean(abs(e) for e in errors), 3) if errors else None,
        "rmse_h": round(math.sqrt(fmean(e * e for e in errors)), 3) if errors else None,
        "bias_h": round(fmean(errors), 3) if errors else None,
    }

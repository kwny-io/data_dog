"""Normalize motor positions for comparison without rewriting the recorded device names."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from ..data_plane.events import NormalizedTelemetryEvent

_LEGS = {f"joint_motor.{end}_{side}" for end in ("front", "rear") for side in ("left", "right")}
_CODES = {"unknown": 0, "legacy": 1, "standard": 2}


def infer_convention(components: set[str]) -> str:
    axes = {part.rpartition("_")[2] for part in components if part.rpartition("_")[0] in _LEGS}
    if ("thigh" in axes) == ("calf" in axes):
        return "unknown"
    return "legacy" if "calf" in axes else "standard"


def resolve_axis(component: str, convention: str) -> str:
    leg, _, axis = component.rpartition("_")
    if leg not in _LEGS:
        return ""
    if axis == "hip":
        return component
    if convention == "legacy":
        return {"knee": leg + "_thigh", "calf": leg + "_knee"}.get(axis, "")
    if convention == "standard" and axis in {"thigh", "knee"}:
        return component
    return ""


def tag_axes(events: Iterable[NormalizedTelemetryEvent]) -> None:
    """Ingest owns one device and revision. Never borrow hints from another leg or time."""
    frames: dict[tuple[str, str, str], list[NormalizedTelemetryEvent]] = defaultdict(list)
    for event in events:
        leg = event.component_ref.rpartition("_")[0]
        frames[event.occurred_at, leg, event.operating_condition].append(event)
    for batch in frames.values():
        parts = {event.component_ref for event in batch}
        convention = infer_convention(parts)
        declared = {e.metrics.get("_fleet_axes") for e in batch if e.metrics.get("_fleet_axes")}
        if declared:
            if len(declared) != 1:
                raise ValueError("conflicting axis conventions")
            convention = "legacy" if declared == {1} else "standard"
            incompatible = "_thigh" if convention == "legacy" else "_calf"
            if any(part.endswith(incompatible) for part in parts):
                raise ValueError("axis convention incompatible with frame")
        for event in batch:
            event.metrics["_fleet_axes"] = _CODES[convention]

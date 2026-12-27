"""Cross-device reference snapshots from current, manually labelled normal intervals."""
from __future__ import annotations

import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median
from typing import Any, NamedTuple

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from ...data_plane.candidate import _parse_time
from ...prognostics import MIN_SHIFT
from ...storage.db import session_scope
from ...storage.models import FleetDevice, FleetLabel, TelemetryEventRow
from ..deps import require_tenant
from ..fleet import get_device
from ..fleet_axes import infer_convention, resolve_axis
from ..fleet_monitor import CLOCK_TOLERANCE

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])
TARGET_ROWS = 6000
INTERVAL_ROWS = 1800
MAX_INTERVALS = 24
MIN_WINDOWS = 3
MIN_PEERS = 3
TARGET_SECONDS = 60


class Sample(NamedTuple):
    at: float
    part: str
    axis: str
    condition: str
    metrics: dict[str, Any]


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="microseconds")


def _model(device: FleetDevice) -> str:
    # The current fleet ingestion contract validates both fields on every frame.
    config = device.config
    if config.get("vendor", "unitree") == "unitree" and config.get("model", "go2") == "go2":
        return "Unitree Go2"
    return ""


def _read(s: Session, device: FleetDevice, now: float, interval: Any = None
          ) -> tuple[list[Sample], bool]:
    t = TelemetryEventRow
    q = s.query(t.component_ref, t.occurred_at, t.operating_condition, t.metrics).filter(
        t.tenant_id == device.tenant_id, t.device_sn == device.device_id)
    limit = TARGET_ROWS
    archive = device.channel == "file"
    if not archive:
        q = q.filter(t.occurred_at <= _iso(now + CLOCK_TOLERANCE))
    if interval is not None:
        limit = INTERVAL_ROWS
        q = q.filter(t.occurred_at >= _iso(interval.started), t.occurred_at < _iso(interval.ended))
    rows = q.order_by(t.occurred_at.desc(), t.event_id.desc()).limit(limit + 1).all()
    # A truncated frame might omit the component that would disambiguate another leg joint.
    boundary = rows[-1].occurred_at if len(rows) > limit else None
    frames: dict[tuple[float, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for part, stamp, raw, metrics in rows:
        if (stamp == boundary or not isinstance(metrics, dict)
                or metrics.get("_fleet_revision") != device.revision
                or metrics.get("_fleet_replayed") != int(archive)):
            continue
        condition = (raw or "").strip()
        if condition.casefold() in {"", "unknown", "none", "null", "未标注", "未知"}:
            continue
        when = _parse_time(stamp)
        if not when:
            continue
        at = when.timestamp()
        if interval and not interval.started <= at < interval.ended:
            continue
        leg = part.rpartition("_")[0]
        frames[at, leg, condition].setdefault(part, metrics)

    samples = []
    for (at, _, condition), parts in frames.items():
        inferred = infer_convention(set(parts))
        for part, metrics in parts.items():
            if interval and part != interval.component:
                continue
            code = metrics.get("_fleet_axes", 0)
            if type(code) is not int or code not in (0, 1, 2):
                continue
            convention = (inferred, "legacy", "standard")[code]
            axis = resolve_axis(part, convention)
            if axis:
                samples.append(Sample(at, part, axis, condition, metrics))
    return samples, boundary is not None


def _summary(samples: list[Sample]) -> dict[str, Any]:
    windows: dict[str, int] = {}
    values: dict[str, float | None] = {}
    for signal in MIN_SHIFT:
        buckets: dict[int, list[float]] = defaultdict(list)
        for sample in samples:
            v = sample.metrics.get(signal)
            if (type(v) is int or type(v) is float) and abs(v) <= 1e7 and math.isfinite(v):
                buckets[int(sample.at)].append(v if signal == "temperature" else abs(v))
        windows[signal] = len(buckets)
        values[signal] = (median(median(v) for v in buckets.values())
                          if len(buckets) >= MIN_WINDOWS else None)
    return {"windows": windows, "values": values}


def _library(s: Session, device: FleetDevice, axis: str, condition: str,
             now: float) -> tuple[list[dict[str, Any]], bool]:
    # Fleet's motor-log-v2 gateway admits only Unitree Go2. Never pool file replays
    # with online acquisition, including when both are registered as simulation.
    d, label = FleetDevice, FleetLabel
    parts = {axis}
    if axis.endswith("_thigh"):
        parts.add(axis.removesuffix("_thigh") + "_knee")
    if axis.endswith("_knee"):
        parts.add(axis.removesuffix("_knee") + "_calf")
    # Give each peer's newest interval priority before selecting second intervals.
    rank = func.row_number().over(partition_by=label.device_id,
                                  order_by=(label.ended.desc(), label.label_id))
    intervals = (s.query(d, label.label_id, label.revision, label.started, label.ended,
                         label.component, rank.label("position"))
                 .select_from(d)
                 .join(label, and_(d.tenant_id == label.tenant_id, d.device_id == label.device_id))
                 .filter(d.tenant_id == device.tenant_id, d.source == device.source,
                         d.device_id != device.device_id, d.serial != device.serial,
                         d.channel == "file" if device.channel == "file" else d.channel != "file",
                         label.kind == "normal", label.started < label.ended,
                         label.component.in_(parts))
                 .order_by(rank, label.ended.desc(), label.label_id).limit(MAX_INTERVALS + 1).all())
    sources: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[Sample]] = defaultdict(list)
    limited = len(intervals) > MAX_INTERVALS
    for interval in intervals[:MAX_INTERVALS]:
        peer = interval[0]
        if _model(peer) != _model(device):
            continue
        samples, clipped = _read(s, peer, now, interval)
        limited |= clipped
        kept = [v for v in samples if v.axis == axis and v.condition == condition]
        if not kept:
            continue
        grouped[peer.device_id].extend(kept)
        source = sources.setdefault(peer.device_id, {
            "device_id": peer.device_id, "serial": peer.serial, "revision": peer.revision,
            "intervals": [],
        })
        source["intervals"].append({
            "label_id": interval.label_id, "revision": interval.revision,
            "started": interval.started, "ended": interval.ended,
            "component": interval.component, "samples": len(kept), "limited": clipped,
        })
    for key, source in sources.items():
        source.update(_summary(grouped[key]))
    return list(sources.values()), limited


def _compare(target: dict[str, Any], sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    signals = []
    for signal, floor in MIN_SHIFT.items():
        observed = target["values"][signal]
        peers = [p["values"][signal] for p in sources if p["values"][signal] is not None]
        reference = mad = delta = threshold = None
        status = "insufficient_target" if observed is None else "insufficient_peers"
        if len(peers) >= MIN_PEERS:
            reference = median(peers)
            mad = median(abs(v - reference) for v in peers)
            threshold = max(floor, 3 * 1.4826 * mad)
            if observed is not None:
                delta = observed - reference
                status = "above" if delta > threshold else "below" if delta < -threshold else "within"
        signals.append({"signal": signal, "observed": observed, "windows": target["windows"][signal],
                        "peer_count": len(peers), "reference": reference, "mad": mad, "delta": delta,
                        "threshold": threshold, "status": status})
    return signals


@router.get("/devices/{key}/benchmarks")
def benchmarks(key: str, tenant: str = Depends(require_tenant),
               axis: str = Query("", max_length=120), condition: str = Query("", max_length=40)):
    with session_scope(tenant_id=tenant) as s:
        device = get_device(s, tenant, key)
        now = time.time()
        model = _model(device)
        samples, limited = _read(s, device, now) if model else ([], False)
        axes = list(dict.fromkeys(v.axis for v in samples))
        selected = axis or next(iter(axes), "")
        conditions = list(dict.fromkeys(v.condition for v in samples if v.axis == selected))
        mode = condition or next(iter(conditions), "")
        matching = [v for v in samples if v.axis == selected and v.condition == mode]
        result = None
        if matching:
            newest = matching[0].at
            recent = [v for v in matching if newest - v.at < TARGET_SECONDS]
            sources, clipped = _library(s, device, selected, mode, now)
            limited |= clipped
            result = {"axis": selected, "condition": mode, "at": newest, "start": recent[-1].at,
                      "components": sorted({v.part for v in recent}), "sources": sources,
                      "signals": _compare(_summary(recent), sources)}
        return {"ok": True, "source": device.source, "model": model or "未支持的型号",
                "archive": device.channel == "file", "axes": axes, "conditions": conditions,
                "minimum_peers": MIN_PEERS, "minimum_windows": MIN_WINDOWS, "limited": limited,
                "target_seconds": TARGET_SECONDS, "result": result}

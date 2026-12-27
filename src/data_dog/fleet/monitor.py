"""Update the fleet monitor in the telemetry transaction, independently of page views."""
from __future__ import annotations

import copy
import time
import uuid
from datetime import datetime
from statistics import median
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..data_plane.events import NormalizedTelemetryEvent
from ..data_plane.forecast import forecast_to_threshold
from ..storage.models import FleetDevice, FleetMinute, FleetMonitor, FleetWarning

SIGNALS = ("temperature", "current", "torque")
LEGS = ("front_left", "front_right", "rear_left", "rear_right")
JOINTS = frozenset(f"joint_motor.{leg}_{axis}" for leg in LEGS
                   for axis in ("hip", "thigh", "knee", "calf"))
FRESH_SECONDS = 60
CLOCK_TOLERANCE = 5
LABELS = {"temperature": "温度", "current": "电流", "torque": "扭矩"}


def public_warning(w: FleetWarning) -> dict[str, Any]:
    return {**w.details, "id": w.warning_id, "device_id": w.device_id,
            "component": w.component, "signal": w.signal, "state": w.state,
            "level": w.level, "start": w.started, "acknowledged": w.acknowledged}


def unread_warning():
    # Older records lack this key. Grouping a repeat never pretends a user read it.
    return (FleetWarning.acknowledged == 0) & (
        func.coalesce(FleetWarning.details["grouped"].as_boolean(), False).is_(False))


def archive_revision(s: Session, device: FleetDevice) -> None:
    """A new threshold or channel is not evidence of a physical recovery."""
    for w in s.query(FleetWarning).filter_by(tenant_id=device.tenant_id,
                                             device_id=device.device_id, state="active").with_for_update():
        w.state = "historical"
        w.updated = time.time()
        w.details = {**w.details, "reason": w.details["reason"] + " · 配置已变更，旧记录归档"}


def _rise(points: list[list[float]], limit: float) -> bool:
    # Do not extrapolate sub-second fluctuations into maintenance forecasts.
    if len(points) < 6 or points[-1][0] - points[0][0] < 5 or points[-1][1] < .8 * limit:
        return False
    fc = forecast_to_threshold([(p[0], p[1]) for p in points], limit, horizon_hours=1,
                               min_confidence=.7)
    return fc.eta_hours is not None


def _update_warning(w: FleetWarning, stamp: float, value: float, event_id: str,
                    urgent: bool, combined: bool, now: float) -> None:
    meta = dict(w.details)
    if value > meta["peak"]:
        meta.update(peak=value, peak_event=event_id)
    meta.update(last=stamp, count=meta["count"] + 1, combined=combined or meta["combined"])
    if urgent and w.level != "urgent":
        w.level = "urgent"
        w.acknowledged = 0
        meta["grouped"] = False
    if combined:
        meta["reason"] = "多指标联合预警"
    elif value >= meta["limit"] and not meta["combined"]:
        meta["reason"] = LABELS[w.signal] + "越线"
    w.details = meta
    w.updated = now


def _new_warning(device: FleetDevice, event: NormalizedTelemetryEvent, stamp: float,
                 name: str, value: float, urgent: bool, historical: bool,
                 replayed: bool, now: float) -> FleetWarning:
    return FleetWarning(
        tenant_id=device.tenant_id, device_id=device.device_id, warning_id=uuid.uuid4().hex,
        component=event.component_ref, signal=name, started=stamp, updated=now,
        state="historical" if historical else "active", level="urgent" if urgent else "watch",
        acknowledged=0, details={"last": stamp, "peak": value, "limit": device.config[name],
                                  "count": 0, "recovered": None, "combined": False,
                                  "reason": LABELS[name] + "持续上升，预计一小时内越线",
                                  "peak_event": event.event_id, "replayed": replayed,
                                  "revision": device.revision},
    )


def _rollup(s: Session, device: FleetDevice, buckets: dict[int, dict[str, Any]]) -> None:
    # One read and at most one write per touched minute, including delayed samples.
    m = FleetMinute
    rows = {b.minute: b for b in s.query(m).filter(
        m.tenant_id == device.tenant_id, m.device_id == device.device_id, m.minute.in_(list(buckets)))}
    for minute, values in buckets.items():
        row = rows.get(minute)
        if not row:
            row = m(tenant_id=device.tenant_id, device_id=device.device_id,
                    minute=minute, samples=0, crossings=0)
            s.add(row)
        row.samples += values["samples"]
        row.crossings += values["crossings"]
        for name in SIGNALS:
            previous = getattr(row, name)
            if name in values and (previous is None or previous < values[name]):
                setattr(row, name, values[name])


def record(s: Session, device: FleetDevice, events: list[NormalizedTelemetryEvent],
           now: float, replayed: bool) -> dict[str, int]:
    """Caller owns the device write lock. Input is unique and ordered by event time."""
    tenant, key = device.tenant_id, device.device_id
    checkpoint = s.get(FleetMonitor, (tenant, key))
    if checkpoint is None:
        # The active-warning query below can autoflush before the first sample is processed.
        checkpoint = FleetMonitor(tenant_id=tenant, device_id=key, revision=device.revision,
                                  snapshot={}, updated=now)
        s.add(checkpoint)
    snap = copy.deepcopy(checkpoint.snapshot) if checkpoint.revision == device.revision else {}
    joints = snap.setdefault("joints", {})
    recent = snap.setdefault("recent_watch", {})
    active = {(w.component, w.signal): w for w in s.query(FleetWarning).filter_by(
        tenant_id=tenant, device_id=key, state="active").with_for_update()}
    buckets: dict[int, dict[str, Any]] = {}
    late: dict[tuple[str, str], FleetWarning] = {}
    created = recovered = 0
    newest: list[dict[str, Any]] = []
    limits = {k: device.config[k] for k in SIGNALS if device.config.get(k)}
    for event in events:
        part, raw = event.component_ref, event.metrics
        stamp = datetime.fromisoformat(event.occurred_at).timestamp()
        readings = {k: raw[k] if k == "temperature" else abs(raw[k]) for k in SIGNALS if k in raw}
        bucket = buckets.setdefault(int(stamp // 60) * 60, {"samples": 0, "crossings": 0})
        bucket["samples"] += 1
        for name, value in readings.items():
            bucket[name] = max(value, bucket.get(name, value))
        over = {k for k, v in readings.items() if k in limits and v >= limits[k]}
        bucket["crossings"] += int(bool(over))
        previous = joints.get(part, {})
        old = previous.get("time")
        late_frame = old is not None and stamp < old
        # Files keep their own event-time history, but never mark a device as online.
        historical = (late_frame or part not in JOINTS or
                      (device.channel != "file" and (replayed or stamp > now + CLOCK_TOLERANCE
                                                     or stamp < now - FRESH_SECONDS)))
        if historical:
            snap["late"] = snap.get("late", 0) + 1
            if stamp > now + CLOCK_TOLERANCE:
                snap["clock_error"] = now
            # Out-of-order data cannot clear or reopen a live incident.
            for name in over:
                target = (part, name)
                w = late.get(target)
                if not w or stamp - w.details["last"] > 5:
                    w = _new_warning(device, event, stamp, name, readings[name], True,
                                     True, True, now)
                    late[target] = w
                    s.add(w)
                    created += 1
                _update_warning(w, stamp, readings[name], event.event_id, True, len(over) > 1, now)
            for name in readings.keys() - over:
                late.pop((part, name), None)
            continue
        gap = old is not None and stamp - old > FRESH_SECONDS
        windows = {} if gap else previous.get("windows", {})
        sequence = raw.get("_fleet_sequence")
        if (device.channel == "dds" and old is not None and not gap
                and sequence is not None and previous.get("sequence") is not None
                and sequence > previous["sequence"] + 1):
            snap["sequence_gap"] = now
        triggered = set(over)
        for name, value in readings.items():
            if name not in limits:
                continue
            series = windows.setdefault(name, [])
            if series and stamp == series[-1][0]:
                series.pop()
            series.append([stamp, value])
            del series[:-36]
            if name not in over and _rise(series, limits[name]):
                triggered.add(name)
        joints[part] = {"time": stamp, "windows": windows, "sequence": sequence,
                        "sample": {"occurred_at": event.occurred_at, "component_ref": part,
                                   "event_id": event.event_id, "metrics": raw}}
        if device.channel != "file":
            newest.append(joints[part]["sample"])
        for name in readings.keys() & limits.keys():
            target = (part, name)
            value = readings[name]
            warning = active.get(target)
            if name not in triggered:
                if warning:
                    # A missing channel is never a recovery signal.
                    warning.state = "recovered"
                    warning.updated = now
                    warning.details = {**warning.details, "recovered": stamp,
                                       "recovery_event": event.event_id}
                    if warning.level == "watch":
                        recent[part + "/" + name] = {
                            "at": stamp, "first": warning.details.get("group_start", warning.started),
                            "id": warning.details.get("group_id", warning.warning_id)}
                    else:
                        recent.pop(part + "/" + name, None)
                    del active[target]
                    recovered += 1
                continue
            peers = [w for (joint, signal), w in active.items()
                     if joint == part and signal != name and signal not in readings
                     and 0 <= stamp - w.details["last"] <= 5]
            combined = len(triggered) > 1 or bool(peers)
            urgent = combined or name in over
            if warning is None:
                warning = _new_warning(device, event, stamp, name, value, urgent, False, replayed, now)
                prior = recent.get(part + "/" + name)
                if (not urgent and prior and 0 <= stamp - prior["at"] <= 60
                        and stamp - prior["first"] <= 300):
                    # Preserve every recovery and recurrence, but keep the inbox quiet
                    # for short, repeated trend oscillations. Crossings always break out.
                    warning.details.update(grouped=True, group_id=prior["id"],
                                           group_start=prior["first"])
                active[target] = warning
                s.add(warning)
                created += 1
            _update_warning(warning, stamp, value, event.event_id, urgent, combined, now)
            for peer in peers:
                if peer.level != "urgent":
                    peer.acknowledged = 0
                peer.level = "urgent"
                peer.details = {**peer.details, "combined": True, "grouped": False,
                                "reason": "多指标联合预警"}
                peer.updated = now
    _rollup(s, device, buckets)
    # Replayed batches can arrive interleaved with live packets in the same flush.
    # They have their own archive and must never replace the current pose or clock.
    if newest or device.channel == "file" or not joints:
        snap["received"] = now
        snap["replayed"] = replayed
    if newest:
        snap["frames"] = (snap.get("frames", []) + newest)[-60:]
    snap["active"] = len(active)
    snap["urgent"] = sum(w.level == "urgent" for w in active.values())
    checkpoint.snapshot = snap
    checkpoint.updated = now
    checkpoint.revision = device.revision
    return {"warnings_created": created, "warnings_recovered": recovered}


def device_monitor(s: Session, device: FleetDevice) -> dict[str, Any]:
    checkpoint = s.get(FleetMonitor, (device.tenant_id, device.device_id))
    warnings = (s.query(FleetWarning).filter_by(tenant_id=device.tenant_id,
                                                device_id=device.device_id)
                .order_by(FleetWarning.updated.desc(), FleetWarning.started.desc(),
                          FleetWarning.warning_id).limit(50).all())
    return describe_monitor(device, checkpoint, warnings)


def describe_monitor(device: FleetDevice, checkpoint: FleetMonitor | None,
                     warnings: list[FleetWarning] | None = None) -> dict[str, Any]:
    """Recompute freshness at read time, even when no more telemetry is arriving."""
    now = time.time()
    current = checkpoint is not None and checkpoint.revision == device.revision
    snap = checkpoint.snapshot if checkpoint is not None and current else {}
    joints = snap.get("joints", {})
    latest = max((j["time"] for j in joints.values()), default=None)
    age = now - latest if latest is not None else None
    replayed = device.channel == "file" or bool(snap.get("replayed"))
    fresh = bool(device.enabled and not replayed and age is not None
                 and -CLOCK_TOLERANCE <= age <= FRESH_SECONDS)
    valid = {k: j for k, j in joints.items() if latest is not None and latest - j["time"] <= 5}
    # The older MuJoCo emitter calls the middle joint knee and the distal joint calf.
    # Resolve the naming convention per leg, without modifying the original evidence.
    expected: set[str] = set()
    ambiguous = False
    for leg in LEGS:
        prefix = f"joint_motor.{leg}_"
        calf = prefix + "calf" in valid
        thigh = prefix + "thigh" in valid
        ambiguous |= calf and thigh and prefix + "knee" in valid
        expected.update((prefix + "hip", prefix + ("knee" if calf and not thigh else "thigh"),
                         prefix + ("calf" if calf else "knee")))
    missing = sorted(expected - valid.keys())
    covered = len(expected) - len(missing)
    issues: list[str] = []
    if ambiguous:
        issues.append("同一条腿同时出现三种关节命名，请核对映射")
    if not device.enabled:
        issues.append("已暂停采集")
    if not snap:
        issues.append("等待当前配置的首批采样")
    elif not joints:
        issues.append("未收到可用的 Go2 关节实时帧")
    if replayed:
        issues.append("文件回放或离线补传，不代表实时连接")
    elif age is not None and age > FRESH_SECONDS:
        issues.append("最新采样超过 60 秒")
    if now - snap.get("clock_error", 0) < FRESH_SECONDS:
        issues.append("采样时间超前，请检查设备时钟")
    if now - snap.get("sequence_gap", 0) < FRESH_SECONDS:
        issues.append("最近一分钟存在 DDS 采样序号缺口")
    if missing:
        issues.append(f"末帧附近缺少 {len(missing)} 个关节")
    if snap.get("late"):
        issues.append(f"本配置累计 {snap['late']} 条迟到、补传或未识别记录")
    hz = []
    ratios = []
    for joint in valid.values():
        points = joint["windows"].get("temperature", [])
        if len(points) >= 2 and points[-1][0] > points[0][0]:
            hz.append((len(points) - 1) / (points[-1][0] - points[0][0]))
        for name, series in joint["windows"].items():
            if latest - series[-1][0] <= 5:
                ratios.append(series[-1][1] / device.config[name])
    incomplete = False
    for name in SIGNALS:
        if device.config.get(name) and any(name not in j["windows"] or
                                           latest - j["windows"][name][-1][0] > 5
                                           for j in valid.values()):
            incomplete = True
            issues.append(LABELS[name] + "读数不全")
    active = snap.get("active", 0)
    risk = "urgent" if snap.get("urgent") else "watch" if active else "normal"
    score = None
    if ratios and not missing and not ambiguous and not incomplete and (fresh or device.channel == "file"):
        # Worst joint dominates. A serious fault cannot disappear in a fleet average.
        cost = min(1, max(0, (max(ratios) - .70) / .30)) * 65
        score = min(round(100 - cost), {"normal": 100, "watch": 75, "urgent": 35}[risk])
    return {"score": score, "level": risk if active or score is not None else "unknown",
            "quality": {"fresh": fresh, "age_s": round(age, 2) if age is not None else None,
                        "coverage": round(100 * covered / len(expected), 1),
                        "components": covered, "missing": missing, "issues": issues,
                        "last_event": latest, "last_receive": snap.get("received"),
                        "replayed": replayed, "hz": round(median(hz), 2) if hz else None},
            "warnings": [public_warning(w) for w in warnings or []], "active": active,
            "updated": checkpoint.updated if current and checkpoint is not None else 0}

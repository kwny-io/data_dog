"""Blind simulation replay of the fleet monitor's left front knee temperature rule."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from .data_plane.events import NormalizedTelemetryEvent
from .fleet import monitor as fleet_monitor
from .fleet.operations import Profile, device_key
from .storage.db import Base
from .storage.models import FleetDevice, FleetMinute, FleetMonitor, FleetWarning

_COMPONENT = "joint_motor.front_left_knee"


def _temperatures(events: list[dict], device: FleetDevice) -> list[NormalizedTelemetryEvent]:
    """Project the trial's LowState events onto the measured channel without filling gaps."""
    readings = []
    seen: set[str] = set()
    for event in events:
        if event.get("component_hint") != _COMPONENT:
            continue
        eid = event.get("event_id")
        if not isinstance(eid, str) or not eid or eid in seen:
            continue
        stamp, payload = event.get("occurred_at"), event.get("payload_inline")
        if not isinstance(stamp, str) or not isinstance(payload, str):
            continue
        try:
            at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if at.tzinfo is None:
                continue
            utc = at.astimezone(timezone.utc).isoformat(timespec="microseconds")
            data = json.loads(payload)
        except (ValueError, OverflowError):
            continue
        temp = data.get("temperature") if isinstance(data, dict) else None
        if type(temp) is not int and type(temp) is not float:
            continue
        if abs(temp) > 1e7 or not math.isfinite(temp):
            continue
        seen.add(eid)
        readings.append(NormalizedTelemetryEvent(
            event_id=eid, tenant_id=device.tenant_id, device_sn=device.device_id,
            occurred_at=utc, component_type="joint_motor", component_instance="front_left_knee",
            metrics={"temperature": float(temp)},
        ))
    return sorted(readings, key=lambda e: e.occurred_at)


def _first_urgent(device: FleetDevice, readings: list[NormalizedTelemetryEvent]) -> NormalizedTelemetryEvent | None:
    """Observe the first actual urgent transition, including escalation of an earlier watch."""
    if not readings:
        return None
    engine = create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine, tables=[
            Base.metadata.tables[model.__tablename__] for model in (FleetMonitor, FleetMinute, FleetWarning)
        ])
        urgent = select(FleetWarning.warning_id).filter_by(
            tenant_id=device.tenant_id, device_id=device.device_id, component=_COMPONENT,
            signal="temperature", level="urgent", state="active",
        )
        with Session(engine) as session:
            for event in readings:
                stamp = datetime.fromisoformat(event.occurred_at).timestamp()
                fleet_monitor.record(session, device, [event], now=stamp, replayed=True)
                if session.scalar(urgent) is not None:
                    return event
    finally:
        engine.dispose()
    return None


def analyze_detection(case: dict) -> dict[str, Any]:
    """Return measured event-time delay, independently of the scenario and reference."""
    profile = Profile(serial=case.get("serial", "SIM-TRIAL-01"), source="simulation", channel="file")
    device = FleetDevice(
        tenant_id="offline-trial", device_id=device_key(profile.source, profile.serial),
        serial=profile.serial, source=profile.source, channel=profile.channel, revision=1,
        config={"temperature": profile.temperature},
    )
    readings = _temperatures(case["events"], device)
    crossings = [e for e in readings if e.metrics["temperature"] >= profile.temperature]
    first = crossings[0] if crossings else None
    alert = _first_urgent(device, readings)
    delay = None
    if first and alert:
        delay = (datetime.fromisoformat(alert.occurred_at)
                 - datetime.fromisoformat(first.occurred_at)).total_seconds()
    return {
        "detected": alert is not None,
        "delay_s": delay,
        "rule": "data_dog.service.fleet_monitor.record: temperature >= Profile.temperature (urgent)",
        "threshold_c": profile.temperature,
        "component": _COMPONENT,
        "samples": len(readings),
        "hot_samples": len(crossings),
        "peak_c": max((e.metrics["temperature"] for e in readings), default=None),
        "first_crossing_at": first.occurred_at if first else None,
        "detected_at": alert.occurred_at if alert else None,
        "detected_event_id": alert.event_id if alert else None,
    }

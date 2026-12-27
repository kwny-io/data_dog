"""Deterministic Go2 LowState fixtures for offline commissioning trials."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from .fleet_worker import low_state

_SERIAL = "SIM-TRIAL-01"
_HZ = 5
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_TARGET = "joint_motor.front_left_knee"

# Independent test oracle in physical slot order. Do not derive it from the
# adapter's mapping: the same mistake would then appear on both sides.
_POSITIONS = tuple(
    f"joint_motor.{leg}_{axis}"
    for leg in ("front_right", "front_left", "rear_right", "rear_left")
    for axis in ("hip", "thigh", "knee")
)


def _frame(scenario: str, seq: int, count: int):
    motors = []
    truth = {}
    for slot, part in enumerate(_POSITIONS):
        temperature = float(40 + slot % 7 + ((seq - 1) // 25) % 3)
        if scenario == "hot" and part == _TARGET and seq > count // 3:
            temperature = 105.0
        # Distinct position and torque signatures identify even equal-temperature slots.
        q = round((0.02, 0.8, -1.4)[slot % 3] + slot * 0.002 + (seq % 5) * 0.001, 3)
        torque = round((-1) ** slot * (0.5 + slot / 10), 1)
        truth[part] = {"temperature": temperature, "q": q, "torque": torque}
        if scenario == "offset" and part == _TARGET:
            temperature += 8
        motors.append(SimpleNamespace(temperature=temperature, q=q, tau_est=torque))

    # LowState has 20 motor slots. The last eight must never become joint events.
    motors.extend(SimpleNamespace(temperature=0, q=0.0, tau_est=0.0) for _ in range(8))
    imu = SimpleNamespace(rpy=(0.01, -0.02, 0.03))
    return SimpleNamespace(tick=seq * 200, motor_state=motors, imu_state=imu), truth


def build_case(scenario: str, seconds: int = 10) -> dict:
    """Generate a fresh trial with per-event references in °C, radians and N·m."""
    if scenario not in ("nominal", "offset", "gap", "hot"):
        raise ValueError("scenario 须为 nominal、offset、gap 或 hot")
    if type(seconds) is not int or not 10 <= seconds <= 60:
        raise ValueError("seconds 须为 10 至 60 的整数")

    count = seconds * _HZ
    events = []
    reference = {}
    for seq in range(1, count + 1):
        now = _START + timedelta(seconds=(seq - 1) / _HZ)
        frame, truth = _frame(scenario, seq, count)
        batch = low_state(frame, "3.2.1", now.isoformat(), sequence=seq)
        if len(batch) != len(truth) or {e["component_hint"] for e in batch} != truth.keys():
            raise ValueError("LowState 应恰好输出 12 个不同的标准关节")
        for raw in batch:
            part = raw["component_hint"]
            expected = truth[part]
            payload = json.loads(raw["payload_inline"])
            if any(payload[name] != expected[name] for name in ("q", "torque")):
                raise ValueError(f"LowState 电机槽位与关节不一致 · {part}")

            fault = scenario == "gap" and part == _TARGET
            if fault and 10 <= seq <= 14:
                continue
            payload.update(simulation=True, axis_convention="standard")
            event = {
                **raw,
                "device_sn": _SERIAL,
                "payload_inline": json.dumps(payload, allow_nan=False),
            }
            if fault and 30 <= seq <= 32:
                event["received_at"] = (now - timedelta(seconds=10)).isoformat()
            events.append(event)
            reference[event["event_id"]] = expected
            if fault and seq == 20:
                events.append(event.copy())

    return {
        "scenario": scenario,
        "seconds": seconds,
        "hz": _HZ,
        "serial": _SERIAL,
        "events": events,
        "reference": reference,
    }

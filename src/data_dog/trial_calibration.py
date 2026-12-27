"""Read-only comparison of a simulated LowState trial with its known reference."""

import json
import math
from statistics import fmean, pstdev
from typing import TypeGuard

# Standard LowState axes, as in fleet_setup. Do not infer legacy knee/calf names.
_JOINTS = tuple(
    f"joint_motor.{leg}_{axis}"
    for leg in ("front_left", "front_right", "rear_left", "rear_right")
    for axis in ("hip", "thigh", "knee")
)
_LIMIT_C = 3.0  # Exercise only. This is not a device safety limit.


def _number(value: object) -> TypeGuard[int | float]:
    # Same numeric domain as service.fleet.ingest, including rejection of bool.
    return (type(value) is int or type(value) is float) and abs(value) <= 1e7 and math.isfinite(value)


def _payload(raw: object) -> dict:
    if not isinstance(raw, str):
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict) or data.get("axis_convention", "standard") != "standard":
        return {}
    return data


def _compare(samples: list[tuple[dict, dict]], frames: int) -> dict:
    errors: dict[str, list[float]] = {"temperature": [], "torque": [], "q": []}
    complete = current = 0
    for observed, reference in samples:
        current += _number(observed.get("current"))
        matched = 0
        for key, values in errors.items():
            reading, target = observed.get(key), reference.get(key)
            if _number(reading) and _number(target):
                values.append(reading - target)
                matched += 1
        complete += matched == len(errors)

    temperature = errors["temperature"]
    bias = fmean(temperature) if temperature else None
    return {
        "expected_pairs": frames,
        "valid_pairs": complete,
        "missing_pairs": frames - complete,
        "temperature_pairs": len(temperature),
        "temperature_missing": frames - len(temperature),
        "temperature_bias_c": bias,
        "temperature_stddev_c": pstdev(temperature) if temperature else None,
        "temperature_mae_c": fmean(map(abs, temperature)) if temperature else None,
        "temperature_rmse_c": math.sqrt(fmean(v * v for v in temperature)) if temperature else None,
        "torque_pairs": len(errors["torque"]),
        "torque_missing": frames - len(errors["torque"]),
        "torque_bias_nm": fmean(errors["torque"]) if errors["torque"] else None,
        "angle_pairs": len(errors["q"]),
        "angle_missing": frames - len(errors["q"]),
        "angle_bias_rad": fmean(errors["q"]) if errors["q"] else None,
        "current_samples": current,
        "current_missing": frames - current,
        "current_available": current > 0,
        "outlier": abs(bias) > _LIMIT_C if bias is not None else None,
    }


def analyze_calibration(case: dict) -> dict:
    """Pair by exact event ID. Count each joint at most once per sequence.

    Errors are signed observation minus reference. Only complete triples count
    towards valid_pairs; individual signals retain their own denominators.
    """
    seconds, hz = case.get("seconds"), case.get("hz", 5)
    frames = (
        seconds * hz if type(seconds) is int and type(hz) is int and seconds > 0 and hz > 0 else 0
    )
    references = case.get("reference")
    if not isinstance(references, dict):
        references = {}
    samples: dict[str, list[tuple[dict, dict]]] = {joint: [] for joint in _JOINTS}
    seen_ids, seen_slots = set(), set()
    duplicates = invalid = unmatched = 0
    for event in case.get("events") or ():
        if not isinstance(event, dict):
            invalid += 1
            continue
        joint, event_id = event.get("component_hint"), event.get("event_id")
        sequence = event.get("sequence")
        if (
            not isinstance(joint, str)
            or joint not in samples
            or not isinstance(event_id, str)
            or not event_id.strip()
            or type(sequence) is not int
            or sequence < 1
            or (frames and sequence > frames)
        ):
            invalid += 1
            continue
        slot = (joint, sequence)
        if event_id in seen_ids or slot in seen_slots:
            duplicates += 1
            continue
        seen_ids.add(event_id)
        seen_slots.add(slot)
        reference = references.get(event_id)
        if not isinstance(reference, dict):
            unmatched += 1
            reference = {}
        samples[joint].append((_payload(event.get("payload_inline")), reference))

    if not frames:
        frames = len({seq for _, seq in seen_slots})
    joints = {name: _compare(rows, frames) for name, rows in samples.items()}
    biases = [abs(row["temperature_bias_c"]) for row in joints.values() if row["temperature_pairs"]]
    flagged = [name for name, row in joints.items() if row["outlier"]]
    totals = {
        key: sum(row[key] for row in joints.values())
        for key in (
            "expected_pairs",
            "valid_pairs",
            "missing_pairs",
            "temperature_pairs",
            "torque_pairs",
            "angle_pairs",
            "current_samples",
            "current_missing",
        )
    }
    advice = []
    if flagged:
        advice.append("请复核" + "、".join(flagged) + "的温度参考值、传感器安装和采样条件。")
    if totals["missing_pairs"] or not biases:
        advice.append("配对不完整，请核对关节映射、缺帧和参考读数后重新采样。")
    if totals["current_missing"] or not totals["current_samples"]:
        advice.append("电流采样不全，请核对独立电流测量通道，勿用扭矩换算。")
    return {
        **totals,
        "duplicates": duplicates,
        "invalid_events": invalid,
        "unmatched_events": unmatched,
        "outliers": len(flagged),
        "temperature_bias_limit_c": _LIMIT_C,
        "max_abs_temperature_bias_c": max(biases, default=None),
        "current_available": totals["current_samples"] > 0,
        "units": {"temperature": "°C", "torque": "N·m", "q": "rad", "current": "A"},
        "joints": joints,
        "recommendations": advice,
    }

"""Read-only quality diagnostics for the single-device LowState simulation."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

# low_state maps the DDS calf slot to knee. Never derive the denominator
# from the components or sequence numbers that happened to arrive.
_JOINTS = tuple(
    f"joint_motor.{leg}_{axis}"
    for leg in ("front_left", "front_right", "rear_left", "rear_right")
    for axis in ("hip", "thigh", "knee")
)
_HZ = 5
_PERIOD_MS = 1000 // _HZ
_TOLERANCE_MS = 50
_SKEW_SECONDS = 5
_ADVICE = {
    "invalid_window": "检查模拟参数，时长应为 10 至 60 整秒，采样率应为 5 Hz。",
    "invalid_events": "检查 events 列表和每条事件的对象结构。",
    "invalid_sequences": "检查帧序号是否从 1 开始，并排查采集器重启或跨窗口混入。",
    "unknown_joints": "核对 DDS 电机槽位和关节映射，原生输出应将 calf 映射为 knee。",
    "duplicates": "按帧序号和关节核查重复发布、断线补传及事件去重。",
    "id_conflicts": "同一事件编号指向不同关节点，请核查事件编号生成逻辑。",
    "missing": "按示例帧和关节检查电机槽位、订阅丢包及缓存溢出。",
    "missing_frames": "整帧缺失，请核对采集线程、DDS 订阅和补传记录。",
    "invalid_timestamps": "采集和接收时间均须为含时区的 ISO 时间，请核对序列化格式。",
    "early_receipts": "接收时间早于采集时间超过 5 秒，请核对时区及两端校时配置。",
    "delayed_receipts": "接收滞后超过 5 秒，请区分队列积压、离线补传与时钟偏差。",
    "invalid_payloads": "检查模拟标记、标准坐标系和温度、扭矩、位置及姿态的有限数值。",
    "out_of_order": "较早帧的数据迟到，请核对发布顺序、并发合流及补传次序。",
    "inconsistent_frames": "同帧采集时间不一致，请检查组帧和时间戳写入位置。",
    "time_reversals": "按序号排列后模拟采集时间未递增，请检查时钟回拨或时间精度。",
    "interval_errors": "按序号差核对 200 毫秒采样节拍，请检查采样限频和调度抖动。",
    "insufficient_timing": "至少需要两个有有效采集时间的不同帧才能判断帧间隔。",
}


def _stamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _valid_sample(raw: Any) -> bool:
    if not isinstance(raw, str):
        return False
    try:
        data = json.loads(raw)
        return (
            isinstance(data, dict)
            and data.get("simulation") is True
            and data.get("axis_convention") == "standard"
            and all(type(data.get(k)) in (int, float) and math.isfinite(data[k])
                    for k in ("temperature", "torque", "q", "roll", "pitch", "yaw"))
        )
    except (ValueError, OverflowError, RecursionError):
        return False


def analyze_quality(case: dict) -> dict:
    """Compare simulated events to the declared window, without reading the host clock."""
    counts: Counter[str] = Counter()
    examples: dict[str, list[dict[str, Any]]] = defaultdict(list)

    def issue(code: str, **location: Any) -> None:
        counts[code] += 1
        if location and len(examples[code]) < 3:
            examples[code].append(location)

    if not isinstance(case, dict):
        case = {}
    seconds, hz = case.get("seconds"), case.get("hz")
    frames = 0
    if type(seconds) is int and 10 <= seconds <= 60 and type(hz) is int and hz == _HZ:
        frames = seconds * _HZ
    else:
        issue("invalid_window")
    events = case.get("events")
    if not isinstance(events, list):
        issue("invalid_events")
        events = []

    seen: set[tuple[int, str]] = set()
    ids: dict[str, tuple[int, str]] = {}
    frame_times: dict[int, list[datetime]] = defaultdict(list)
    late_frames: set[int] = set()
    highest = usable = 0
    for index, event in enumerate(events if frames else []):
        if not isinstance(event, dict):
            issue("invalid_events", index=index)
            continue
        seq, joint = event.get("sequence"), event.get("component_hint")
        if type(seq) is not int or not 1 <= seq <= frames:
            issue("invalid_sequences", index=index)
            continue
        if joint not in _JOINTS:
            issue("unknown_joints", index=index, sequence=seq)
            continue
        point = {"sequence": seq, "component_hint": joint}
        occurred = _stamp(event.get("occurred_at"))
        received = _stamp(event.get("received_at"))
        good_clock = False
        if occurred is None or received is None:
            issue("invalid_timestamps", **point)
        else:
            lag = (received - occurred).total_seconds()
            if lag < -_SKEW_SECONDS:
                issue("early_receipts", **point, lag_ms=round(lag * 1000, 3))
            elif lag > _SKEW_SECONDS:
                issue("delayed_receipts", **point, lag_ms=round(lag * 1000, 3))
            else:
                good_clock = True

        # Check clocks even on replayed records but never repair a slot with a replay.
        key = (seq, joint)
        event_id = event.get("event_id")
        if isinstance(event_id, str) and event_id and ids.setdefault(event_id, key) != key:
            issue("id_conflicts", **point)
            issue("duplicates", **point)
            continue
        if key in seen:
            issue("duplicates", **point)
            continue
        seen.add(key)
        if seq < highest and seq not in late_frames:
            issue("out_of_order", **point, after_sequence=highest)
            late_frames.add(seq)
        highest = max(highest, seq)
        if occurred is not None:
            frame_times[seq].append(occurred)
        if not _valid_sample(event.get("payload_inline")):
            issue("invalid_payloads", **point)
        elif good_clock:
            usable += 1

    missing_by_joint: Counter[str] = Counter()
    complete = 0
    for seq in range(1, frames + 1):
        absent = [joint for joint in _JOINTS if (seq, joint) not in seen]
        if not absent:
            complete += 1
        elif len(absent) == len(_JOINTS):
            issue("missing_frames", sequence=seq)
        for joint in absent:
            missing_by_joint[joint] += 1
            issue("missing", sequence=seq, component_hint=joint)

    # Collapse a frame to one central timestamp. A lost frame is a gap in the
    # sequence, not automatically a clock error or 12 separate interval errors.
    intervals: list[float] = []
    previous: tuple[int, datetime] | None = None
    for seq, stamps in sorted(frame_times.items()):
        ordered = sorted(stamps)
        stamp = ordered[len(ordered) // 2]
        if ordered[0] != ordered[-1]:
            issue("inconsistent_frames", sequence=seq)
        if previous is not None:
            last, start = previous
            delta = round((stamp - start).total_seconds() * 1000, 3)
            expected_ms = (seq - last) * _PERIOD_MS
            intervals.append(delta)
            if delta <= 0:
                issue("time_reversals", sequence=seq, previous=last)
            if abs(delta - expected_ms) > _TOLERANCE_MS:
                issue("interval_errors", sequence=seq, previous=last,
                      actual_ms=delta, expected_ms=expected_ms)
        previous = seq, stamp
    if not intervals:
        issue("insufficient_timing")

    expected = frames * len(_JOINTS)
    diagnostics = [
        {"code": code, "count": counts[code], "advice": advice, "examples": examples[code]}
        for code, advice in _ADVICE.items() if counts[code]
    ]
    return {
        "time_basis": "simulation",
        "time_note": "仅比较模拟采集与接收时间，无法据此验证真机校时或现场网络时延。",
        "status": "unavailable" if not usable else "degraded" if diagnostics else "ok",
        "available": usable > 0,
        "expected": expected, "unique": len(seen), "usable": usable,
        "coverage": len(seen) / expected if expected else 0.0,
        "usable_coverage": usable / expected if expected else 0.0,
        "clock_errors": counts["invalid_timestamps"] + counts["early_receipts"],
        "complete_frames": complete, "missing_by_joint": dict(missing_by_joint),
        "interval_available": bool(intervals), "expected_interval_ms": _PERIOD_MS,
        "min_interval_ms": min(intervals, default=None),
        "max_interval_ms": max(intervals, default=None),
        **{code: counts[code] for code in _ADVICE},
        "diagnostics": diagnostics,
    }

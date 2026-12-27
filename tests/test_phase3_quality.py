"""Small synthetic LowState-shaped inputs. No collector or simulator required."""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from data_dog.trial_quality import analyze_quality

BASE = datetime(2001, 1, 1, tzinfo=timezone.utc)
JOINTS = [f"joint_motor.{leg}_{joint}" for leg in
          ("front_left", "front_right", "rear_left", "rear_right")
          for joint in ("hip", "thigh", "knee")]
KNEE = "joint_motor.front_left_knee"
SAMPLE = dict(temperature=35, torque=0, q=0.2, roll=0, pitch=0, yaw=0,
              simulation=True, axis_convention="standard")


def event(seq, joint=KNEE, *, ms=0, lag=0, **readings):
    when = BASE + timedelta(milliseconds=200 * (seq - 1) + ms)
    return {
        "sequence": seq, "component_hint": joint, "event_id": f"{seq}-{joint}",
        "occurred_at": when.isoformat().replace("+00:00", "Z"),
        "received_at": (when + timedelta(seconds=lag)).astimezone(
            timezone(timedelta(hours=8))).isoformat(),
        "payload_inline": json.dumps({**SAMPLE, **readings}),
    }


def case(events):
    return {"scenario": "nominal", "serial": "SIM-TRIAL-01", "seconds": 10,
            "hz": 5, "events": events, "reference": {}}


def test_full_window_uses_simulated_time_without_current_or_wall_clock():
    sample = case([event(seq, joint, temperature=103 if joint == KNEE else 35)
                   for seq in range(1, 51) for joint in JOINTS])
    original = copy.deepcopy(sample)
    result = analyze_quality(sample)
    assert sample == original
    assert result["expected"] == result["unique"] == result["usable"] == 600
    assert result["coverage"] == result["usable_coverage"] == 1.0
    assert result["missing"] == result["duplicates"] == result["clock_errors"] == 0
    assert result["complete_frames"] == 50 and result["missing_frames"] == 0
    assert result["time_basis"] == "simulation" and "模拟" in result["time_note"]
    assert result["status"] == "ok" and result["diagnostics"] == []
    assert result["min_interval_ms"] == result["max_interval_ms"] == 200


def test_gap_cannot_be_filled_by_replay_or_unexpected_joint():
    events = [event(seq, joint) for seq in range(1, 51) for joint in JOINTS
              if (seq, joint) != (3, KNEE)]
    events[0] = event(1, JOINTS[0], lag=-10)
    events.extend([{**events[1], "event_id": "different-id"},
                   event(3, "joint_motor.front_left_calf"), event(3, "joint_motor.unknown"),
                   event(0), event(51), {**event(1), "sequence": True},
                   {**event(2), "sequence": 2.0}])
    result = analyze_quality(case(events))
    assert result["unique"] == 599 and result["missing"] == 1
    assert result["missing_by_joint"] == {KNEE: 1}
    assert result["duplicates"] == 1 and result["out_of_order"] == 0
    assert result["unknown_joints"] == 2 and result["invalid_sequences"] == 4
    assert result["coverage"] == 599 / 600 and result["usable_coverage"] == 598 / 600
    assert result["clock_errors"] == result["early_receipts"] == 1
    assert result["status"] == "degraded"
    issues = {e["code"]: e for e in result["diagnostics"]}
    assert issues["early_receipts"]["examples"][0]["lag_ms"] == -10000
    assert issues["missing"]["examples"] == [{"sequence": 3, "component_hint": KNEE}]
    assert "关节" in issues["missing"]["advice"]


def test_duplicate_id_does_not_cover_another_slot_or_hide_early_receipt():
    first = event(1)
    result = analyze_quality(case([first, event(1, lag=-10),
                                   {**event(2), "event_id": first["event_id"]}]))
    assert result["duplicates"] == 2 and result["id_conflicts"] == 1
    assert result["clock_errors"] == 1
    assert result["unique"] == result["usable"] == 1
    assert result["missing"] == 599 and result["missing_frames"] == 49


def test_arrival_order_and_lost_frames_are_separate_from_timing():
    result = analyze_quality(case([event(1), event(4), event(2), event(2, JOINTS[0])]))
    assert result["out_of_order"] == 1
    assert result["missing_frames"] == 47 and result["clock_errors"] == 0
    assert result["interval_errors"] == 0 and result["max_interval_ms"] == 400
    assert result["interval_available"]


def test_bad_frame_cadence_and_inconsistent_timestamps():
    result = analyze_quality(case([event(1), event(2, ms=100), event(3, ms=-200),
                                   event(3, JOINTS[0], ms=-210)]))
    assert result["inconsistent_frames"] == 1
    assert result["interval_errors"] == 2 and result["time_reversals"] == 1
    assert result["out_of_order"] == 0
    assert result["min_interval_ms"] == -100 and result["max_interval_ms"] == 300


def test_invalid_clocks_are_unusable_and_not_interpreted_in_host_timezone():
    result = analyze_quality(case([
        {**event(1), "occurred_at": "2001-01-01T00:00:00"},
        {**event(2), "received_at": "invalid"},
        {**event(3), "received_at": None},
        event(4, lag=12),
    ]))
    assert result["unique"] == 4 and result["clock_errors"] == 3
    assert result["delayed_receipts"] == 1
    assert result["usable"] == 0 and not result["available"]
    assert result["status"] == "unavailable"


def test_unusable_readings_and_broken_records_do_not_inflate_usable_coverage():
    readings = [event(1, q=float("nan")), event(2, torque=True), event(3, simulation=False),
                event(4, axis_convention="other"), {**event(5), "payload_inline": "{"},
                {**event(6), "payload_inline": "{}"}, None, {}, {"sequence": 1, "component_hint": []}]
    result = analyze_quality(case(readings))
    assert result["invalid_payloads"] == 6 and result["unique"] == 6
    assert result["usable_coverage"] == 0 and result["status"] == "unavailable"
    assert result["invalid_events"] == result["invalid_sequences"] == result["unknown_joints"] == 1
    assert all(len(issue["examples"]) <= 3 for issue in result["diagnostics"])
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("bad", [{"seconds": 0}, {"seconds": 61}, {"seconds": True},
                                 {"hz": 1}, {"hz": 5.0}, {"seconds": "10"}])
def test_bad_window_has_no_denominator(bad):
    result = analyze_quality({**case([event(1)]), **bad})
    assert result["expected"] == result["unique"] == result["missing"] == 0
    assert result["status"] == "unavailable" and result["invalid_window"]
    assert result["coverage"] == 0.0 and not result["interval_available"]


def test_empty_long_window_does_not_assume_a_normal_interval():
    result = analyze_quality({**case([]), "seconds": 60})
    assert result["expected"] == result["missing"] == 3600
    assert result["missing_frames"] == 300 and result["coverage"] == 0.0
    assert not result["available"] and not result["interval_available"]
    assert result["min_interval_ms"] is result["max_interval_ms"] is None
    assert result["insufficient_timing"] == 1


def test_late_replayed_frame_cannot_mask_gap_across_equivalent_timezones():
    # Frame 3 is lost. Frame 2 arrives twice after frame 4, restoring the raw count.
    events = [event(seq, joint) for seq in (1, 4, 2, 2, *range(5, 51)) for joint in JOINTS]
    late = next(e for e in events if e["sequence"] == 2)
    late["occurred_at"] = late["received_at"]  # Same instant in +08:00 beside UTC peers.
    result = analyze_quality(case(events))
    assert len(events) == result["expected"] == 600
    assert result["unique"] == 588 and result["coverage"] == 588 / 600
    assert result["missing"] == result["duplicates"] == 12
    assert result["missing_frames"] == result["out_of_order"] == 1
    assert result["clock_errors"] == result["inconsistent_frames"] == result["interval_errors"] == 0
    examples = {d["code"]: d["examples"][0] for d in result["diagnostics"]}
    assert examples["missing_frames"]["sequence"] == 3
    assert examples["duplicates"]["sequence"] == examples["out_of_order"]["sequence"] == 2
    assert examples["out_of_order"]["after_sequence"] == 4

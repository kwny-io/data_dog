"""Hand-built 5 Hz simulation frames, no worker, service, external provider or business DB."""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from data_dog.fleet import monitor as fleet_monitor
from data_dog.trial_detection import analyze_detection

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
KNEE = "joint_motor.front_left_knee"


def _frame(seq, temperature, component=KNEE):
    at = START + timedelta(milliseconds=200 * (seq - 1))
    return {
        "event_id": f"{component}-{seq}", "component_hint": component, "sequence": seq,
        "occurred_at": at.isoformat(), "received_at": (at + timedelta(seconds=12)).isoformat(),
        "payload_inline": json.dumps({"simulation": True, "axis_convention": "standard",
                                      "temperature": temperature, "torque": 1.0, "q": 0.1}),
    }


def test_sustained_heat_uses_measurements_only_and_does_not_mutate_input():
    events = [_frame(i, 45 if i < 17 else 105) for i in range(1, 51)]
    # Intentionally wrong name and reference, out-of-order delivery and one duplicate.
    case = {"scenario": "nominal", "events": [*reversed(events), events[16]],
            "reference": {e["event_id"]: {"temperature": 45} for e in events}}
    before = copy.deepcopy(case)
    result = analyze_detection(case)
    assert case == before
    assert result["detected"] is True and result["delay_s"] == 0.0
    assert result["detected_at"] == result["first_crossing_at"] == events[16]["occurred_at"]
    assert result["detected_event_id"] == events[16]["event_id"]
    assert result["component"] == KNEE and result["threshold_c"] == 95
    assert "fleet_monitor.record" in result["rule"]
    assert result["samples"] == 50 and result["hot_samples"] == 34 and result["peak_c"] == 105
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("offset", [0, 8])
def test_gap_offset_clock_anomaly_and_other_hot_joint_do_not_trigger(offset):
    frames = [_frame(i, 40 + (i % 9) + offset) for i in range(1, 51) if i not in (3, 4, 21)]
    frames[5]["occurred_at"] = "2025-12-31T23:55:00Z"
    frames.extend([frames[7].copy(), _frame(21, 108, "joint_motor.front_right_knee")])
    case = {"scenario": "hot", "events": frames,
            "reference": {frames[0]["event_id"]: {"temperature": 105}}}
    result = analyze_detection(case)
    assert result["samples"] == 47 and result["hot_samples"] == 0
    assert result["peak_c"] == 48 + offset
    assert result["detected"] is False and result["delay_s"] is None
    assert result["first_crossing_at"] is result["detected_at"] is None


def test_no_usable_knee_temperature_is_not_evidence_of_heat():
    invalid = [_frame(1, True), _frame(2, "105"), _frame(3, None),
               dict(_frame(4, 105), occurred_at="bad-clock"),
               dict(_frame(5, 105), payload_inline='{"temperature":NaN}'),
               dict(_frame(6, 105), payload_inline="malformed")]
    for events in ([], invalid):
        result = analyze_detection({"events": events})
        assert result["samples"] == 0 and result["peak_c"] is None
        assert result["detected"] is False and result["delay_s"] is None


def test_trend_watch_is_not_the_urgent_event(monkeypatch):
    # Start a watch before the threshold. Its original start must not give a negative delay.
    monkeypatch.setattr(fleet_monitor, "_rise", lambda points, limit: True)
    watch = _frame(1, 92)
    assert not analyze_detection({"events": [watch]})["detected"]
    crossing = _frame(2, 95)
    result = analyze_detection({"events": [watch, crossing]})
    assert result["detected_event_id"] == crossing["event_id"] and result["delay_s"] == 0


@pytest.mark.parametrize("suppress_all", [False, True])
def test_delay_tracks_monitor_output_instead_of_assuming_immediate_detection(monkeypatch, suppress_all):
    original = fleet_monitor.record

    def delayed(session, device, events, now, replayed):
        assert session.get_bind().url.database == ":memory:"
        assert replayed and device.source == "simulation"
        if not suppress_all and events[0].event_id.endswith("-4"):
            return original(session, device, events, now=now, replayed=replayed)
        return {"warnings_created": 0, "warnings_recovered": 0}

    monkeypatch.setattr(fleet_monitor, "record", delayed)
    first, later = _frame(1, 105), _frame(4, 105)
    first["occurred_at"] = "2026-01-01T08:00:00+08:00"
    result = analyze_detection({"events": [later, first]})
    assert result["first_crossing_at"] == "2026-01-01T00:00:00.000000+00:00"
    if suppress_all:
        assert result["detected"] is False and result["delay_s"] is None
    else:
        assert result["detected"] is True and result["delay_s"] == 0.6
        assert result["detected_event_id"] == later["event_id"]


def test_only_measured_knee_crossing_counts_despite_hot_neighbor_and_misleading_reference():
    neighbor = _frame(1, 105, "joint_motor.front_left_thigh")
    below, boundary = _frame(1, 94.99), _frame(2, 95.0)
    case = {"scenario": "offset", "events": [neighbor, below, boundary],
            "reference": {neighbor["event_id"]: {"temperature": 105},
                          below["event_id"]: {"temperature": 102.99},
                          boundary["event_id"]: {"temperature": 87.0}}}
    result = analyze_detection(case)
    assert result["samples"] == 2 and result["hot_samples"] == 1
    assert result["peak_c"] == 95.0 and result["detected"] is True
    assert result["first_crossing_at"] == boundary["occurred_at"]
    assert result["detected_event_id"] == boundary["event_id"] and result["delay_s"] == 0.0

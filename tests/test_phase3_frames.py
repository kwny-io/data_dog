"""Offline trial contracts and an independent inverse Go2 slot check."""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from data_dog import fleet_worker
from data_dog.trial_frames import build_case

KNEE = "joint_motor.front_left_knee"
# Expected standard component -> physical LowState index, independent of both producers.
SLOTS = {
    "front_left_hip": 3,
    "front_left_thigh": 4,
    "front_left_knee": 5,
    "front_right_hip": 0,
    "front_right_thigh": 1,
    "front_right_knee": 2,
    "rear_left_hip": 9,
    "rear_left_thigh": 10,
    "rear_left_knee": 11,
    "rear_right_hip": 6,
    "rear_right_thigh": 7,
    "rear_right_knee": 8,
}


def test_nominal_identity_cadence_and_units():
    case = build_case("nominal")
    assert case["scenario"] == "nominal" and case["serial"] == "SIM-TRIAL-01"
    assert case["seconds"] == 10 and case["hz"] == 5
    assert len(case["events"]) == len(case["reference"]) == 600
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index, event in enumerate(case["events"]):
        assert event["device_sn"] == case["serial"]
        assert (event["vendor"], event["model"]) == ("unitree", "go2")
        assert event["firmware"] == "3.2.1" and event["protocol_version"] == "motor-log-v2"
        assert event["sequence"] == 1 + index // 12
        assert event["occurred_at"] == event["received_at"]
        assert datetime.fromisoformat(event["occurred_at"]) == start + timedelta(
            milliseconds=200 * (index // 12)
        )
        payload = json.loads(event["payload_inline"])
        assert payload["simulation"] is True and payload["axis_convention"] == "standard"
        assert "current" not in payload
        assert [payload[k] for k in ("roll", "pitch", "yaw")] == [0.01, -0.02, 0.03]
        assert 40 <= payload["temperature"] <= 48
        assert case["reference"][event["event_id"]] == {
            k: payload[k] for k in ("temperature", "q", "torque")
        }


def test_all_twelve_physical_slots_including_calf_to_knee():
    events = build_case("nominal")["events"][:12]
    by_joint = {event["component_hint"].removeprefix("joint_motor."): event for event in events}
    assert by_joint.keys() == SLOTS.keys()
    for joint, slot in SLOTS.items():
        event = by_joint[joint]
        assert event["event_id"].endswith(f"-{slot}")
        payload = json.loads(event["payload_inline"])
        assert payload["temperature"] == 40 + slot % 7  # °C
        assert payload["q"] == pytest.approx(
            (0.02, 0.8, -1.4)[slot % 3] + slot * 0.002 + 0.001
        )  # rad
        assert payload["torque"] == pytest.approx((-1) ** slot * (0.5 + slot / 10))  # N·m


def test_swapped_slots_are_detected_even_with_twelve_events(monkeypatch):
    mapping = dict(fleet_worker._SLOT_OF_JOINT)
    mapping["FL_calf"], mapping["FR_calf"] = mapping["FR_calf"], mapping["FL_calf"]
    monkeypatch.setattr(fleet_worker, "_SLOT_OF_JOINT", mapping)
    with pytest.raises(ValueError, match="槽位"):
        build_case("nominal")


@pytest.mark.parametrize("scenario", ["offset", "hot"])
def test_sensor_bias_is_distinct_from_real_heating(scenario):
    case = build_case(scenario, 11)
    baseline = build_case("nominal", 11)
    assert len(case["events"]) == len(case["reference"]) == 55 * 12
    for event in case["events"]:
        eid = event["event_id"]
        payload = json.loads(event["payload_inline"])
        original = baseline["reference"][eid]
        expected = case["reference"][eid]
        target = event["component_hint"] == KNEE
        hot = scenario == "hot" and target and event["sequence"] >= 19
        assert expected == ({**original, "temperature": 105.0} if hot else original)
        bias = 8 if target and scenario == "offset" else 0
        assert payload["temperature"] == expected["temperature"] + bias
        assert payload["q"] == original["q"] and payload["torque"] == original["torque"]


def test_gap_keeps_original_sequences_ids_and_exact_duplicate():
    case = build_case("gap")
    events = case["events"]
    assert len(events) == 596 and len(case["reference"]) == 595
    assert set(case["reference"]) == {e["event_id"] for e in events}
    knee = [e for e in events if e["component_hint"] == KNEE]
    assert [e["sequence"] for e in knee] == [*range(1, 10), *range(15, 21), *range(20, 51)]
    repeated = [e for e in knee if e["sequence"] == 20]
    assert repeated[0] == repeated[1] and repeated[0] is not repeated[1]
    others = Counter(e["component_hint"] for e in events if e["component_hint"] != KNEE)
    assert len(others) == 11 and set(others.values()) == {50}
    for event in events:
        delay = datetime.fromisoformat(event["received_at"]) - datetime.fromisoformat(
            event["occurred_at"]
        )
        skew = event["component_hint"] == KNEE and 30 <= event["sequence"] <= 32
        assert delay == timedelta(seconds=-10 if skew else 0)


def test_reproducible_fresh_results_and_upper_bound():
    first = build_case("gap")
    second = build_case("gap")
    assert first == second
    first["events"][0].clear()
    first["reference"].clear()
    assert second == build_case("gap")
    assert len(build_case("nominal", 60)["events"]) == 3600


@pytest.mark.parametrize(
    "scenario,seconds",
    [
        ("other", 10),
        ("gap", 9),
        ("hot", 61),
        ("offset", 10.0),
        ("nominal", True),
    ],
)
def test_invalid_arguments(scenario, seconds):
    with pytest.raises(ValueError):
        build_case(scenario, seconds)


def test_offset_reference_edits_do_not_leak_into_nominal_case():
    nominal = build_case("nominal")
    offset = build_case("offset")
    eid = next(e["event_id"] for e in nominal["events"] if e["component_hint"] == KNEE)
    original = nominal["reference"][eid].copy()
    assert offset["reference"][eid] == original
    offset["reference"][eid]["temperature"] += 8
    assert nominal["reference"][eid] == original

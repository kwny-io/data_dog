"""Small hand-built trials. No SDK, simulator, hardware, service or database."""

import json
from copy import deepcopy

import pytest

from data_dog.trial_calibration import analyze_calibration

KNEE = "joint_motor.front_left_knee"
JOINTS = [
    f"joint_motor.{end}_{side}_{axis}"
    for end in ("front", "rear")
    for side in ("left", "right")
    for axis in ("hip", "thigh", "knee")
]


def _case():
    return {
        "scenario": "nominal",
        "seconds": 10,
        "hz": 5,
        "serial": "SIM-TRIAL-01",
        "events": [],
        "reference": {},
    }


def _sample(case, sequence, joint=KNEE, *, baseline=40.0, **values):
    event_id = f"{joint}-{sequence}"
    reference = {"temperature": baseline, "torque": -1.0, "q": 0.25}
    data = {**reference, "simulation": True, "axis_convention": "standard", **values}
    case["reference"][event_id] = reference
    event = {
        "component_hint": joint,
        "event_id": event_id,
        "sequence": sequence,
        "payload_inline": json.dumps(data),
    }
    case["events"].append(event)
    return event


@pytest.mark.parametrize("scenario", ["nominal", "offset", "hot"])
def test_temperature_bias_is_relative_to_reference_not_actual_heat(scenario):
    case = _case()
    case["scenario"] = scenario
    for sequence in range(1, 51):
        for joint in JOINTS:
            hot = scenario == "hot" and joint == KNEE and 15 <= sequence <= 35
            offset = scenario == "offset" and joint == KNEE
            baseline = 85.0 if hot else 40.0
            _sample(
                case,
                sequence,
                joint,
                baseline=baseline,
                temperature=baseline + (8 if offset else 0),
            )
    before = deepcopy(case)
    result = analyze_calibration(case)
    assert case == before
    assert set(result["joints"]) == set(JOINTS)
    assert result["valid_pairs"] == result["expected_pairs"] == 600
    assert result["missing_pairs"] == 0
    assert result["current_available"] is False and result["current_missing"] == 600
    assert result["outliers"] == (1 if scenario == "offset" else 0)
    assert result["max_abs_temperature_bias_c"] == (8.0 if scenario == "offset" else 0.0)
    knee = result["joints"][KNEE]
    assert knee["outlier"] is (scenario == "offset")
    assert knee["temperature_stddev_c"] == 0
    assert knee["temperature_pairs"] == 50
    if scenario == "offset":
        assert any(KNEE in advice for advice in result["recommendations"])
    json.dumps(result, allow_nan=False)


def test_signed_errors_population_scatter_strict_threshold_and_units():
    case = _case()
    _sample(case, 1, temperature=39, torque=-2, q=0)
    _sample(case, 2, temperature=47, torque=-4, q=-0.5)
    _sample(case, 1, JOINTS[0], temperature=36.5)
    _sample(case, 1, JOINTS[1], temperature=37)
    result = analyze_calibration(case)
    assert result["units"] == {"temperature": "°C", "torque": "N·m", "q": "rad", "current": "A"}
    knee = result["joints"][KNEE]
    assert knee["temperature_bias_c"] == 3
    assert knee["temperature_mae_c"] == 4
    assert knee["temperature_stddev_c"] == 4
    assert knee["temperature_rmse_c"] == 5
    assert knee["torque_bias_nm"] == -2 and knee["angle_bias_rad"] == -0.5
    assert knee["outlier"] is False
    assert result["joints"][JOINTS[1]]["outlier"] is False
    assert result["joints"][JOINTS[0]]["temperature_bias_c"] == -3.5
    assert result["outliers"] == 1
    assert result["max_abs_temperature_bias_c"] == 3.5


def test_gap_replay_clock_and_missing_reference():
    case = _case()
    case["scenario"] = "gap"
    first = _sample(case, 1, temperature=48)
    case["events"].append({**first, "received_at": "2026-12-01T00:00:00+00:00"})
    case["events"].append({**first, "event_id": "same-slot"})
    case["reference"]["same-slot"] = {"temperature": 100}
    second = _sample(case, 3)
    second.update(occurred_at="2026-12-01T00:00:10+00:00", received_at="2026-12-01T00:00:00+00:00")
    unmatched = _sample(case, 4, temperature=150)
    del case["reference"][unmatched["event_id"]]
    result = analyze_calibration(case)
    assert result["duplicates"] == 2 and result["unmatched_events"] == 1
    assert result["valid_pairs"] == 2 and result["missing_pairs"] == 598
    assert result["joints"][KNEE]["temperature_bias_c"] == 4
    assert result["joints"][KNEE]["temperature_missing"] == 48
    absent = result["joints"][JOINTS[-1]]
    assert absent["valid_pairs"] == 0 and absent["missing_pairs"] == 50
    assert absent["outlier"] is None and absent["temperature_bias_c"] is None


@pytest.mark.parametrize(
    "bad", [None, True, "1.5", float("nan"), float("inf"), float("-inf"), 10**100]
)
def test_invalid_signals_are_missing_independently_and_never_synthesize_current(bad):
    case = _case()
    one = _sample(case, 1, torque=12, q=0.5, temperature=bad, current=bad)
    case["reference"][one["event_id"]]["q"] = bad
    two = _sample(case, 2, temperature=45, torque=bad)
    del case["reference"][two["event_id"]]["temperature"]
    result = analyze_calibration(case)
    assert result["temperature_pairs"] == result["valid_pairs"] == 0
    assert result["angle_pairs"] == result["torque_pairs"] == 1
    assert result["max_abs_temperature_bias_c"] is None and result["outliers"] == 0
    assert result["current_available"] is False
    knee = result["joints"][KNEE]
    assert knee["torque_bias_nm"] == 13 and knee["angle_bias_rad"] == 0
    assert knee["temperature_stddev_c"] is None and knee["temperature_rmse_c"] is None
    json.dumps(result, allow_nan=False)


def test_current_zero_is_a_reading_and_needs_no_reference_current():
    case = _case()
    _sample(case, 1, current=0.0)
    _sample(case, 2, torque=999)
    result = analyze_calibration(case)
    assert result["current_available"] is True
    assert result["current_samples"] == 1 and result["current_missing"] == 599
    assert result["joints"][KNEE]["current_missing"] == 49


def test_invalid_id_axis_sequence_and_payload_do_not_create_data():
    case = _case()
    _sample(case, 1, axis_convention="legacy")
    _sample(case, 2)["payload_inline"] = "{not json"
    _sample(case, 3)["payload_inline"] = "[]"
    _sample(case, 4)["event_id"] = ""
    _sample(case, 5, "joint_motor.front_left_calf")
    _sample(case, 51)
    _sample(case, True)
    case["events"].append(None)
    result = analyze_calibration(case)
    assert result["invalid_events"] == 5
    assert result["valid_pairs"] == 0 and result["missing_pairs"] == 600
    assert result["max_abs_temperature_bias_c"] is None
    assert result["joints"][KNEE]["temperature_missing"] == 50
    assert len(result["joints"]) == 12


def test_empty_case_has_no_false_zero_bias():
    result = analyze_calibration(_case())
    assert result["outliers"] == 0 and result["max_abs_temperature_bias_c"] is None
    assert result["current_available"] is False
    assert all(row["temperature_bias_c"] is None for row in result["joints"].values())
    assert result["recommendations"]


def test_cancelling_errors_preserve_scatter_and_partial_pairs():
    case = _case()
    _sample(case, 1, temperature=46, torque=0, q=0, current=0)
    partial = _sample(case, 2, temperature=34)
    del case["reference"][partial["event_id"]]["q"]
    _sample(case, 3, temperature=None, torque=None)

    result = analyze_calibration(case)
    knee = result["joints"][KNEE]
    assert knee["valid_pairs"] == 1 and knee["missing_pairs"] == 49
    assert knee["temperature_pairs"] == knee["torque_pairs"] == knee["angle_pairs"] == 2
    assert knee["current_samples"] == 1
    assert knee["temperature_bias_c"] == result["max_abs_temperature_bias_c"] == 0
    assert knee["temperature_stddev_c"] == knee["temperature_rmse_c"] == 6
    assert result["outliers"] == 0

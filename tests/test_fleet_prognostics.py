"""Prognosis checks with hand-computable censored lifetimes and observed windows."""
import pytest

from data_dog.prognostics import drift, survival


def test_censored_tie_is_in_risk_set_before_failure():
    observed = [(10, "failure"), (20, "failure"), (20, "preventive"),
                (40, "failure"), (50, "failure"), (60, "active"), (70, "retired")]
    result = survival(observed, 10)
    assert result["eligible"] == 6
    assert result["eligible_failures"] == 3
    horizon = result["horizons"][0]
    assert horizon["hours"] == 24
    assert horizon["survival"] == pytest.approx(5 / 6, abs=0.0001)
    assert result["median_h"] == 40
    assert len(result["horizons"]) == 1


def test_short_or_unsupported_tail_is_not_extrapolated():
    assert survival([(10, "failure")] * 4, 0)["median_h"] is None
    censored = [(10, "preventive")] * 6 + [(30, "failure"), (60, "failure")]
    assert survival(censored, 5)["horizons"] == []
    assert survival(censored, None)["age_h"] is None


def test_persistent_shift_uses_disjoint_baseline_and_absolute_current():
    readings = [(i * 30, {"current": -2}) for i in range(10)]
    observed = [(i * 30, {"current": -4}) for i in range(10, 13)]
    result = drift(readings + observed, {"current": 5})[0]
    assert result["status"] == "drift" and result["delta"] == 2
    assert result["baseline"] == 2 and result["reference_count"] == 10
    assert drift(readings + observed[:-1], {})[0]["status"] == "unknown"
    assert drift(readings + observed[:2] + [(360, {"current": 2})], {})[0]["status"] == "stable"

"""Check the full LowState, scoring, storage and web example contract."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "fleet_single_trial.py"
TARGET = "joint_motor.front_left_knee"


def test_complete_report_is_reproducible_in_isolation(tmp_path):
    unused = tmp_path / "unused.sqlite"
    env = dict(os.environ, DD_DATABASE_URL=f"sqlite:///{unused.as_posix()}",
               DD_FLEET_SPOOL_DIR=str(tmp_path / "unused-spool"),
               DD_NOTIFY_ENABLED="0", DD_IM_WEBHOOK_URL="do-not-export", DD_RATE_BURST="1",
               TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path))
    result = subprocess.run(
        [sys.executable, str(CLI), "--json", "--details"],
        cwd=tmp_path, env=env, capture_output=True, timeout=180,
    )
    assert result.returncode == 0, result.stdout[:300]
    assert not unused.exists() and not (tmp_path / "unused-spool").exists()
    assert not list(tmp_path.glob("data-dog-single-*"))
    assert b"do-not-export" not in result.stdout and b"payload_inline" not in result.stdout
    assert len(result.stdout.splitlines()) == 1
    data = json.loads(result.stdout)
    cases = {row["scenario"]: row for row in data["cases"]}
    assert data["ok"] and len(cases) == 4
    for name, row in cases.items():
        cal, quality, detection = (row.pop(k) for k in ("calibration", "quality", "detection"))
        assert len(cal["joints"]) == 12 and cal["current_samples"] == 0
        assert cal["valid_pairs"] == quality["unique"]
        assert cal["joints"][TARGET]["temperature_bias_c"] == (8 if name == "offset" else 0)
        assert quality["missing_by_joint"].get(TARGET, 0) == (5 if name == "gap" else 0)
        assert detection["detected"] == (name == "hot")
        if name == "hot":
            assert detection["peak_c"] == 105 and detection["delay_s"] == 0
            assert detection["first_crossing_at"] == detection["detected_at"]
    sample = json.loads((ROOT / "web/lib/single-trial-example.json").read_bytes())
    for report in (data, sample):
        assert report["soak"].pop("elapsed_seconds") > 0
    assert data == sample


@pytest.mark.parametrize("option,value", [
    ("--seconds", "9"), ("--seconds", "61"), ("--soak-seconds", "0"), ("--soak-seconds", "601"),
])
def test_invalid_duration_cannot_launch_adhoc_tasks(option, value, tmp_path):
    run = subprocess.run([sys.executable, str(CLI), option, value, "--json"], cwd=tmp_path,
                         capture_output=True, timeout=30)
    assert run.returncode == 2
    assert not list(tmp_path.iterdir())


def test_wrong_joint_or_missing_quality_issue_fails_the_trial(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import fleet_single_trial

    from data_dog import trial_calibration, trial_quality

    original_cal = trial_calibration.analyze_calibration
    original_quality = trial_quality.analyze_quality

    def wrong_joint(case):
        data = original_cal(case)
        joints = data["joints"]
        other = "joint_motor.rear_left_knee"
        joints[TARGET], joints[other] = joints[other], joints[TARGET]
        return data

    def undercount(case):
        data = original_quality(case)
        data["clock_errors"] -= 1
        return data

    monkeypatch.setattr(trial_calibration, "analyze_calibration", wrong_joint)
    assert not fleet_single_trial.analyze("offset", 10, "")["ok"]
    monkeypatch.setattr(trial_calibration, "analyze_calibration", original_cal)
    monkeypatch.setattr(trial_quality, "analyze_quality", undercount)
    assert not fleet_single_trial.analyze("gap", 10, "")["ok"]

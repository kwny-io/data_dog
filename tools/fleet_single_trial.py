"""Rehearse one Go2 with synthetic LowState frames. No network or production writes."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ("nominal", "offset", "gap", "hot")
SERIAL = "SIM-TRIAL-01"
SCHEMA = "data_dog.single_trial.v1"
TENANT = "single-trial"
TARGET = "joint_motor.front_left_knee"


def verify_ingestion(case: dict, url: str) -> None:
    """Exercise the service with the actual generated frames, including a retry."""
    from fleet_stress import _local_sessions

    from data_dog.fleet.operations import Profile, ingest, register
    from data_dog.storage.models import TelemetryEventRow

    events = case["events"]
    with _local_sessions(url) as sessions:
        with sessions.begin() as s:
            key = register(s, TENANT, Profile(
                serial=SERIAL, source="simulation", channel="http", enabled=True,
            )).device_id

        auth = {"tenant_id": TENANT, "device_sn": key}
        for start in range(0, len(events), 60):
            batch = events[start:start + 60]
            with sessions.begin() as s:
                outcome = ingest(s, TENANT, key, batch, auth=auth)
                if not outcome["ok"] or outcome["accepted"] != len(batch):
                    raise ValueError("unexpected admission")
        with sessions.begin() as s:
            retry = ingest(s, TENANT, key, events[:60], auth=auth)
            if retry["accepted"] or retry["duplicates"] != 60:
                raise ValueError("retry mismatch")
            rows = s.query(TelemetryEventRow).filter_by(tenant_id=TENANT, device_sn=key)
            expected = {(e["sequence"], e["component_hint"]): json.loads(e["payload_inline"])
                        for e in events}
            for row in rows:
                metrics = row.metrics
                sample = expected.pop((metrics["_fleet_sequence"], row.component_ref))
                if metrics.get("current") is not None or any(
                    not math.isclose(metrics[k], sample[k], rel_tol=1e-6, abs_tol=1e-7)
                    for k in ("temperature", "torque", "q")
                ):
                    raise ValueError("sensor mismatch")
            if expected:
                raise ValueError("missing stored samples")


def analyze(name: str, seconds: int, url: str, *, details: bool = False) -> dict:
    from data_dog.trial_calibration import analyze_calibration
    from data_dog.trial_detection import analyze_detection
    from data_dog.trial_frames import build_case
    from data_dog.trial_quality import analyze_quality

    case = build_case(name, seconds)
    if (case["serial"], case["scenario"], case["hz"], case["seconds"]) != (SERIAL, name, 5, seconds):
        raise ValueError("unexpected source")
    if name == "nominal":
        verify_ingestion(case, url)
    quality = analyze_quality(case)
    cal = analyze_calibration(case)
    detection = analyze_detection(case)
    bias = cal["max_abs_temperature_bias_c"]
    delay = detection["delay_s"]
    gap = name == "gap"
    hot = name == "hot"
    frames = seconds * 5
    expected = frames * 12
    counts = [quality[k] for k in ("missing", "duplicates", "clock_errors")]
    ok = (
        quality["expected"] == expected
        and quality["unique"] + quality["missing"] == expected
        and math.isclose(quality["coverage"], quality["unique"] / expected, abs_tol=1e-4)
        and counts == ([5, 1, 3] if gap else [0, 0, 0])
        and quality["missing_by_joint"].get(TARGET, 0) == counts[0]
        and {d["code"] for d in quality["diagnostics"]} == (
            {"missing", "duplicates", "early_receipts"} if gap else set()
        )
        and cal["valid_pairs"] == quality["unique"]
        and cal["duplicates"] == counts[1]
        and all(row["torque_bias_nm"] == row["angle_bias_rad"] == 0
                for row in cal["joints"].values())
        and cal["joints"][TARGET]["temperature_bias_c"] == (8 if name == "offset" else 0)
        and cal["current_available"] is False
        and cal["outliers"] == int(name == "offset")
        and bias is not None
        and math.isclose(bias, 8.0 if name == "offset" else 0.0, abs_tol=1e-5)
        and detection["component"] == TARGET
        and detection["detected"] is hot
        and (delay is not None and 0 <= delay < seconds if hot else delay is None)
    )
    return {
        "scenario": name, "ok": ok, "frames": frames,
        **{k: quality[k] for k in (
            "expected", "unique", "missing", "duplicates", "clock_errors", "coverage",
        )},
        "calibration_outliers": cal["outliers"], "max_abs_temperature_bias_c": bias,
        "current_available": cal["current_available"],
        "detected": detection["detected"], "delay_s": delay,
        **({"quality": quality, "calibration": cal, "detection": detection} if details else {}),
    }


def soak(seconds: int) -> dict:
    # Reuse the worker: the launcher's timeout covers the entire trial. The soak
    # still initializes separate sessions, service state and a new temporary DB.
    import fleet_soak

    raw = fleet_soak._report(seconds, False)
    start = time.monotonic()
    fleet_soak._run(raw)
    raw["elapsed_seconds"] = round(time.monotonic() - start, 6)
    data = {k: raw[k] for k in (
        "ok", "simulated_seconds", "elapsed_seconds", "expected", "stored", "duplicates",
        "missing", "restarts", "mode",
    )}
    data["ok"] = (
        data["ok"] is True and data["simulated_seconds"] == seconds
        and data["mode"] == "accelerated" and data["restarts"] >= 1
        and data["stored"] == data["expected"] == seconds * 60
        and data["duplicates"] > 0 and data["missing"] == 0
    )
    return data


def run(seconds: int, soak_seconds: int, *, details: bool = False) -> dict[str, Any]:
    from fleet_stress import _sandbox

    with tempfile.TemporaryDirectory(prefix="data-dog-single-") as folder:
        directory = Path(folder)
        with _sandbox(directory, seconds * 60 + 60) as url:
            os.environ.update(
                DD_NOTIFY_ENABLED="0", DD_AUTO_MIGRATE="0", DD_STREAM_ENABLED="0",
                DD_INVESTIGATE_OFFLINE="1",
            )
            cases = [analyze(name, seconds, url, details=details) for name in SCENARIOS]
            continuity = soak(soak_seconds)
    return {
        "schema": SCHEMA, "source": "simulation", "serial": SERIAL,
        "ok": all(case["ok"] for case in cases) and continuity["ok"],
        "seconds": seconds, "hz": 5, "cases": cases, "soak": continuity,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="单台 Go2 离线仿真联调。只使用临时数据库。")
    parser.add_argument("--seconds", type=int, default=10, help="每组模拟秒数，10 至 60")
    parser.add_argument("--soak-seconds", type=int, default=30, help="连续写入模拟秒数，10 至 600")
    parser.add_argument("--json", action="store_true", help="输出可导入单机联调页的 JSON")
    parser.add_argument("--details", action="store_true", help="附加逐关节校准、质量诊断和告警证据")
    args = parser.parse_args()
    if not (10 <= args.seconds <= 60 and 10 <= args.soak_seconds <= 600):
        parser.error("场景时长或连续写入时长超出范围")
    try:
        report = run(args.seconds, args.soak_seconds, details=args.details)
        print(json.dumps(report, allow_nan=False, indent=None if args.json else 2))
        return 0 if report["ok"] else 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    os.environ["PYTHONPATH"] = str(ROOT / "src")
    raise SystemExit(main())

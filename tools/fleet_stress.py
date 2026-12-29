"""Accelerated, single-writer fleet ingestion check. See docs/phase2-stress.md."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_TENANT = "stress"
_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
_JOINTS = tuple(
    f"joint_motor.{end}_{side}_{axis}"
    for end in ("front", "rear")
    for side in ("left", "right")
    for axis in ("hip", "thigh", "knee")
)
_MAX_EVENTS = 36_000
_NOTE = "单进程加速仿真，使用临时 SQLite 和仿真专用突发额度。结果不能证明持续生产容量。"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse normally echoes the invalid input, which may include credentials.
        raise ValueError("参数无效，请查看 --help。")


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _Parser(
        description=_NOTE,
        allow_abbrev=False,
        epilog=f"最多 {_MAX_EVENTS:,} 条首发事件，每条重发一次。",
    )
    parser.add_argument(
        "--devices", type=int, choices=(1, 5, 10), default=1, help="仿真设备数，默认 1"
    )
    parser.add_argument("--seconds", type=int, default=10, help="模拟时长，1 到 60 秒，默认 10")
    parser.add_argument("--hz", type=int, default=5, help="每台每秒帧数，1 到 20，默认 5")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    if not 1 <= args.seconds <= 60 or not 1 <= args.hz <= 20:
        raise ValueError("模拟时长须为 1 至 60 秒，频率须为 1 至 20 Hz，均为整数。")
    if args.devices * args.hz * len(_JOINTS) * args.seconds > _MAX_EVENTS:
        raise ValueError(f"首发最多 {_MAX_EVENTS:,} 条，请降低时长或采样频率。")
    return args


@contextmanager
def _sandbox(directory: Path, burst: int) -> Iterator[str]:
    """Set local paths before importing the service. Never reuse an environment URL."""
    url = f"sqlite:///{(directory / 'stress.sqlite').as_posix()}"
    saved = {k: v for k, v in os.environ.items() if k.startswith(("DD_", "DATA_DOG_"))}
    try:
        for key in saved:
            del os.environ[key]
        os.environ.update(
            DD_DATABASE_URL=url,
            DD_PROJECT_ROOT=str(_ROOT),
            DD_DATA_DIR=str(directory),
            DD_FLEET_SPOOL_DIR=str(directory / "spool"),
            DD_INVESTIGATE_OFFLINE="1",
            DD_STATE_BACKEND="memory",
            DD_RATE_BACKEND="memory",
            DD_RATE_BURST=str(burst),
        )
        yield url
    finally:
        for key in list(os.environ):
            if key.startswith(("DD_", "DATA_DOG_")):
                del os.environ[key]
        os.environ.update(saved)


@contextmanager
def _local_sessions(url: str) -> Iterator[Any]:
    from sqlalchemy.orm import sessionmaker

    from data_dog import plane_runtime as runtime
    from data_dog.state import factory
    from data_dog.state.memory import InMemoryStateStore
    from data_dog.storage import db, models  # noqa: F401  Register ORM tables before create_all.

    # CLI only. Isolate cached candidate/rate state even when tests invoke main twice.
    previous = factory._state, factory._rate, runtime._state
    engine = db.get_engine(url)  # explicit URL bypasses the global engine cache
    try:
        factory._state = factory._rate = InMemoryStateStore()
        runtime._state = runtime.ServiceState()
        db.Base.metadata.create_all(engine)
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        factory._state, factory._rate, runtime._state = previous
        engine.dispose()


def _events(serial: str, second: int, hz: int) -> list[dict[str, Any]]:
    events = []
    for frame in range(second * hz, (second + 1) * hz):
        stamp = (_START + timedelta(seconds=frame / hz)).isoformat(timespec="microseconds")
        for index, joint in enumerate(_JOINTS):
            events.append(
                {
                    "event_id": f"{serial}-{frame}-{index}",
                    "device_sn": serial,
                    "vendor": "unitree",
                    "model": "go2",
                    "protocol_version": "motor-log-v2",
                    "firmware": "3.2.1",
                    "sequence": frame,
                    "occurred_at": stamp,
                    "received_at": stamp,
                    "component_hint": joint,
                    "payload_inline": json.dumps(
                        {
                            "simulation": True,
                            "axis_convention": "standard",
                            "operating_condition": "sim_walk",
                            "temperature": 45 + index + frame % 3,
                            "current": 1.5,
                            "torque": 2.0,
                        }
                    ),
                }
            )
    return events


def _row_counts(sessions: Any) -> dict[tuple[str, str], int]:
    from sqlalchemy import func, select

    from data_dog.storage.models import TelemetryEventRow as Row

    query = select(Row.tenant_id, Row.device_sn, func.count()).group_by(
        Row.tenant_id, Row.device_sn
    )
    with sessions() as session:
        return {(tenant, device): n for tenant, device, n in session.execute(query)}


def _p95_ms(durations_ns: list[int]) -> float:
    return sorted(durations_ns)[math.ceil(0.95 * len(durations_ns)) - 1] / 1_000_000


def _send(sessions: Any, devices: dict[str, str], seconds: int, hz: int) -> dict[str, Any]:
    from data_dog.fleet.operations import ingest

    accepted = duplicates = 0
    durations = []
    start = time.perf_counter_ns()
    for second in range(seconds):
        for serial, key in devices.items():
            batch = _events(serial, second, hz)
            before = time.perf_counter_ns()
            with sessions.begin() as session:
                result = ingest(
                    session, _TENANT, key, batch, auth={"tenant_id": _TENANT, "device_sn": key}
                )
                if not result["ok"]:
                    raise RuntimeError("ingest failed")
            durations.append(time.perf_counter_ns() - before)
            accepted += result["accepted"]
            duplicates += result["duplicates"]
    elapsed = (time.perf_counter_ns() - start) / 1_000_000_000
    return {
        "accepted": accepted,
        "duplicates": duplicates,
        "elapsed_seconds": elapsed,
        "batch_count": len(durations),
        "batch_p95_ms": _p95_ms(durations),
    }


def _measure(sessions: Any, args: argparse.Namespace) -> dict[str, Any]:
    from data_dog.fleet.operations import Profile, register

    devices = {}
    with sessions.begin() as session:
        for n in range(args.devices):
            serial = f"stress-{n + 1:02d}"
            spec = Profile(serial=serial, source="simulation", channel="http", enabled=True)
            devices[serial] = register(session, _TENANT, spec).device_id

    per_device = args.seconds * args.hz * len(_JOINTS)
    expected = {(_TENANT, key): per_device for key in devices.values()}
    target = args.devices * per_device
    first = _send(sessions, devices, args.seconds, args.hz)
    rows = _row_counts(sessions)
    replay = _send(sessions, devices, args.seconds, args.hz)
    final_rows = _row_counts(sessions)
    replay["rows"] = sum(final_rows.values())
    checks = {
        "first_counts": first["accepted"] == target and first["duplicates"] == 0,
        "rows_per_device": rows == expected,
        "replay_counts": replay["accepted"] == 0 and replay["duplicates"] == target,
        "rows_unchanged": final_rows == rows,
    }
    replay["ok"] = (
        checks["replay_counts"] and checks["rows_unchanged"] and checks["rows_per_device"]
    )
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "mode": "accelerated_simulation",
        "database": "temporary_sqlite",
        "note": _NOTE,
        "devices": args.devices,
        "simulated_seconds": args.seconds,
        "hz": args.hz,
        "joints": len(_JOINTS),
        "burst_per_device": per_device,
        "target_events_per_second": args.devices * args.hz * len(_JOINTS),
        "target_events": target,
        **first,
        "rows": sum(rows.values()),
        "throughput_events_per_second": round(first["accepted"] / first["elapsed_seconds"], 2),
        "replay": replay,
    }


def _run(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fleet-stress-") as tmp:
        with _sandbox(Path(tmp), args.seconds * args.hz * len(_JOINTS)) as url:
            with _local_sessions(url) as sessions:
                return _measure(sessions, args)


def _human(report: dict[str, Any]) -> str:
    if "error" in report:
        return report["error"]
    replay = report["replay"]
    labels = {
        "first_counts": "首发计数",
        "rows_per_device": "各设备行数",
        "replay_counts": "重发计数",
        "rows_unchanged": "重发前后行数",
    }
    failed = [labels[key] for key, passed in report["checks"].items() if not passed]
    return "\n".join(
        [
            report["note"],
            f"{report['devices']} 台 × {report['hz']} Hz × {report['joints']} 关节，"
            f"模拟 {report['simulated_seconds']} 秒，单台突发额度 {report['burst_per_device']} 条",
            f"理论每秒 {report['target_events_per_second']} 条，共 {report['target_events']} 条",
            f"首发接收 {report['accepted']} 条，重复 {report['duplicates']} 条，落库 {report['rows']} 行",
            f"首发耗时 {report['elapsed_seconds']:.4f} 秒，实测每秒 {report['throughput_events_per_second']} 条，"
            f"{report['batch_count']} 批，批写 p95 {report['batch_p95_ms']:.3f} 毫秒",
            f"全量重发耗时 {replay['elapsed_seconds']:.4f} 秒，新增 {replay['accepted']} 条，"
            f"识别重复 {replay['duplicates']} 条，落库 {replay['rows']} 行",
            "、".join(failed) + "核对失败" if failed else "接收、行数与去重核对通过",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = _parse(argv)
    except ValueError as exc:
        report = {"ok": False, "error": str(exc)}
        code = 2
    else:
        try:
            report = _run(args)
        except Exception:
            # Never include exception text, connection strings, environment or paths.
            report = {"ok": False, "error": "仿真执行失败，请检查项目依赖、临时目录和采集配置。"}
        code = 0 if report["ok"] else 1
    if "--json" in argv:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    else:
        print(_human(report), file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.path.insert(0, str(_ROOT / "src"))
    sys.dont_write_bytecode = True
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())

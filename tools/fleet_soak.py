"""Single-device soak and reconnect check on a disposable SQLite database."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    sys.dont_write_bytecode = True

if __package__:
    from . import fleet_stress as stress
else:
    import fleet_stress as stress

_HZ = 5
_JOINTS = 12
_TENANT = "soak"
_SERIAL = "soak-01"
_LIMIT = 86_400
_NOTE = "单台仿真设备，临时 SQLite。仅模拟连接重建，不能证明真机或生产环境的持续运行能力。"


def _report(seconds: int, realtime: bool) -> dict[str, Any]:
    expected = seconds * _HZ * _JOINTS
    return {
        "ok": False,
        "mode": "realtime" if realtime else "accelerated",
        "simulated_seconds": seconds,
        "elapsed_seconds": 0.0,
        "expected": expected,
        "accepted": 0,
        "stored": 0,
        "unique": 0,
        "missing": expected,
        "duplicates": 0,
        "restarts": 0,
        "audit_complete": False,
        "note": _NOTE,
    }


def _batches(seconds: int, per_frame: bool) -> Iterator[list[dict[str, Any]]]:
    step = _JOINTS if per_frame else _HZ * _JOINTS
    for second in range(seconds):
        events = stress._events(_SERIAL, second, _HZ)
        for offset in range(0, len(events), step):
            yield events[offset : offset + step]


def _submit(sessions: Any, key: str, batch: list[dict[str, Any]]) -> dict[str, Any]:
    from data_dog.fleet.operations import ingest

    with sessions.begin() as session:
        result = ingest(session, _TENANT, key, batch, auth={"tenant_id": _TENANT, "device_sn": key})
        if not result["ok"]:
            raise RuntimeError("ingest failed")
    return result


def _count(sessions: Any) -> int:
    from sqlalchemy import func, select

    from data_dog.storage.models import TelemetryEventRow as Row

    with sessions() as session:
        return session.scalar(select(func.count()).select_from(Row))


def _audit(sessions: Any, key: str, frames: int) -> dict[str, Any]:
    from sqlalchemy import func, select

    from data_dog.storage.models import TelemetryEventRow as Row

    # Both scans follow existing indexes. Never retain a set of every event or frame.
    ids = select(Row.event_id).where(Row.tenant_id == _TENANT).distinct().subquery()
    samples = (
        select(Row.component_ref, Row.occurred_at, Row.metrics)
        .where(Row.tenant_id == _TENANT, Row.device_sn == key)
        .order_by(Row.component_ref, Row.occurred_at, Row.event_id, Row.created_day)
        .execution_options(yield_per=240)
    )
    last = dict.fromkeys(stress._JOINTS, -1)
    missing = dict.fromkeys(stress._JOINTS, frames)
    invalid = 0
    with sessions() as session:
        stored = session.scalar(select(func.count()).select_from(Row))
        unique = session.scalar(select(func.count()).select_from(ids))
        for joint, stamp, metrics in session.execute(samples):
            seq = metrics.get("_fleet_sequence")
            if joint not in last or type(seq) is not int or not last[joint] < seq < frames:
                invalid += 1
                continue
            expected_time = stress._START + timedelta(seconds=seq / _HZ)
            if stamp != expected_time.isoformat(timespec="microseconds"):
                invalid += 1
                continue
            last[joint] = seq
            missing[joint] -= 1
    return {
        "stored": stored,
        "unique": unique,
        "missing": sum(missing.values()),
        "missing_by_joint": missing,
        "invalid": invalid,
        "audit_complete": True,
    }


def _wait_until(deadline: float) -> None:
    delay = deadline - time.monotonic()
    if delay > 0:
        time.sleep(delay)


def _exercise(url: str, report: dict[str, Any]) -> None:
    from data_dog.fleet.operations import Profile, register

    seconds = report["simulated_seconds"]
    realtime = report["mode"] == "realtime"
    # Even a one-second smoke test must write more data after reconnecting.
    per_frame = realtime or seconds == 1
    count = seconds * (_HZ if per_frame else 1)
    midpoint = count // 2
    batches = _batches(seconds, per_frame)
    fresh_ok = True

    def send(sessions: Any, index: int) -> list[dict[str, Any]]:
        nonlocal fresh_ok
        batch = next(batches)
        if realtime:
            _wait_until(start + index / _HZ)
        result = _submit(sessions, key, batch)
        report["accepted"] += result["accepted"]
        fresh_ok &= result["accepted"] == len(batch) and result["duplicates"] == 0
        return batch

    with stress._local_sessions(url) as sessions:
        profile = Profile(serial=_SERIAL, source="simulation", channel="http", enabled=True)
        with sessions.begin() as session:
            key = register(session, _TENANT, profile).device_id
        start = time.monotonic()
        for index in range(midpoint):
            committed = send(sessions, index)
        before = _count(sessions)

    # The first engine has been disposed. Reopen the same file, without registering again.
    with stress._local_sessions(url) as sessions:
        report["restarts"] += 1
        reopened = _count(sessions)
        replay = _submit(sessions, key, committed)
        after = _count(sessions)
        report.update(
            replayed=len(committed),
            replay_accepted=replay["accepted"],
            duplicates=replay["duplicates"],
            rows_before_restart=before,
            rows_after_restart=reopened,
            rows_after_replay=after,
        )
        for index in range(midpoint, count):
            send(sessions, index)
        if realtime:
            _wait_until(start + seconds)
        report["write_seconds"] = round(time.monotonic() - start, 6)
        report.update(_audit(sessions, key, seconds * _HZ))

    checks = {
        "ingest": fresh_ok and report["accepted"] == report["expected"],
        "restart": before == reopened == midpoint * (_JOINTS if per_frame else _HZ * _JOINTS),
        "replay": replay["accepted"] == 0
        and replay["duplicates"] == len(committed)
        and after == reopened,
        "unique": report["stored"] == report["unique"] == report["expected"],
        "continuity": report["missing"] == report["invalid"] == 0,
    }
    report.update(checks=checks, ok=all(checks.values()))


def _run(report: dict[str, Any]) -> None:
    burst = report["expected"] if report["mode"] == "accelerated" else 400
    with tempfile.TemporaryDirectory(prefix="fleet-soak-") as tmp:
        with stress._sandbox(Path(tmp), burst) as url:
            _exercise(url, report)


def _human(report: dict[str, Any]) -> str:
    if "error" in report:
        return report["error"]
    mode = "按真实时间" if report["mode"] == "realtime" else "加速"
    status = "通过" if report["ok"] else "失败"
    return (
        f"{mode}仿真 {report['simulated_seconds']} 秒，耗时 {report['elapsed_seconds']:.3f} 秒，核对{status}。\n"
        f"预期 {report['expected']} 条，落库 {report['stored']} 条，唯一 {report['unique']} 条，"
        f"缺失 {report['missing']} 条。重连 {report['restarts']} 次，识别重复 {report['duplicates']} 条。\n"
        + _NOTE
    )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = stress._Parser(description=_NOTE, allow_abbrev=False)
    parser.add_argument("--seconds", type=int, default=30, help="模拟时长，1 至 86400 秒，默认 30")
    parser.add_argument("--realtime", action="store_true", help="按每帧 200 毫秒的时间表运行")
    parser.add_argument("--json", action="store_true", help="仅输出一行 JSON")
    try:
        args = parser.parse_args(argv)
        if not 1 <= args.seconds <= _LIMIT:
            raise ValueError("模拟时长须为 1 至 86400 秒的整数。")
    except ValueError as exc:
        report = _report(0, "--realtime" in argv)
        report["error"] = str(exc)
        code = 2
    else:
        report = _report(args.seconds, args.realtime)
        start = time.monotonic()
        try:
            _run(report)
            code = 0 if report["ok"] else 1
        except KeyboardInterrupt:
            report.update(ok=False, error="运行已中断，连续性核对未完成。")
            code = 130
        except Exception:
            # Do not print exception text, credentials, SQL parameters or temporary paths.
            report.update(ok=False, error="仿真执行失败，请检查依赖、临时磁盘空间及写入权限。")
            code = 1
        report["elapsed_seconds"] = round(float(time.monotonic() - start), 6)
    if "--json" not in argv:
        print(_human(report), file=sys.stderr if code else sys.stdout)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())

"""Paced fleet writers and concurrent history/monitor reads on a fresh SQLite database."""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __package__:
    from . import fleet_stress as stress
else:
    import fleet_stress as stress

_HZ = 5
_BATCH = _HZ * len(stress._JOINTS)
_TENANT = "concurrency"


def _stats(values: list[float]) -> dict[str, int | float]:
    ordered = sorted(values)
    return {
        "count": len(values),
        **{f"p{p}_ms": round(1000 * ordered[math.ceil(p * len(values) / 100) - 1], 3)
           for p in (95, 99) if ordered},
    }


def _live_count(sessions: Any, tenant: str, targets: list[tuple[str, str]],
                last_sequence: int, last_time: datetime) -> int:
    """Verify every joint reached the last frame, outside the timed workload."""
    from data_dog.fleet.monitor import device_monitor
    from data_dog.fleet.operations import get_device
    from data_dog.storage.models import FleetMonitor

    count = 0
    with sessions() as s:
        for _, key in targets:
            device = get_device(s, tenant, key)
            quality = device_monitor(s, device)["quality"]
            checkpoint = s.get(FleetMonitor, (tenant, key))
            snap = checkpoint.snapshot if checkpoint else {}
            joints = snap.get("joints", {})
            if (quality["fresh"] and not quality["replayed"] and not snap.get("late")
                    and set(joints) == set(stress._JOINTS) and all(
                        j.get("sequence") == last_sequence and j.get("time") == last_time.timestamp()
                        for j in joints.values())):
                count += 1
    return count


def _measure(sessions: Any, devices: int, seconds: int, readers: int, *,
             tenant: str | None = None, live_clock: bool = False) -> dict[str, Any]:
    from data_dog.fleet.monitor import device_monitor
    from data_dog.fleet.operations import Profile, get_device, history, ingest, register

    if tenant is None:
        tenant = _TENANT
    targets = []
    with sessions.begin() as s:
        for n in range(devices):
            cfg = Profile(serial=f"sim-load-{n}", source="simulation", channel="http", enabled=True)
            targets.append((cfg.serial, register(s, tenant, cfg).device_id))

    stop = Event()
    barrier = Barrier(devices + readers + 1, timeout=30)

    def write(serial: str, key: str) -> tuple[list[float], list[float], int, int]:
        latencies, delays = [], []
        accepted = duplicates = 0
        barrier.wait()
        for second in range(seconds):
            due = start + second
            if stop.wait(max(0, due - time.monotonic())):
                break
            batch = stress._events(serial, second, _HZ)
            if live_clock:
                # Use the scheduled event clock even when a writer falls behind.
                for event in batch:
                    stamp = origin + timedelta(seconds=event["sequence"] / _HZ)
                    event["occurred_at"] = event["received_at"] = stamp.isoformat(timespec="microseconds")
            # Replay one committed batch at midpoint while the readers stay active.
            for replay in range(2 if second == seconds // 2 else 1):
                before = time.monotonic()
                with sessions.begin() as s:
                    result = ingest(s, tenant, key, batch,
                                    auth={"tenant_id": tenant, "device_sn": key})
                now = time.monotonic()
                counts = result["accepted"], result["duplicates"]
                if not result["ok"] or counts != ((0, _BATCH) if replay else (_BATCH, 0)):
                    raise RuntimeError("unexpected ingestion counts")
                accepted += counts[0]
                duplicates += counts[1]
                if not replay:
                    latencies.append(now - before)
                    delays.append(now - due)
        return latencies, delays, accepted, duplicates

    def read(offset: int) -> tuple[list[float], int]:
        durations = []
        nonempty = 0
        barrier.wait()
        while not stop.is_set():
            key = targets[(offset + len(durations)) % devices][1]
            before = time.monotonic()
            with sessions() as s:
                snapshot = device_monitor(s, get_device(s, tenant, key))
                rows = history(s, tenant, key, limit=60)
                if not snapshot or len({row["event_id"] for row in rows}) != len(rows):
                    raise RuntimeError("invalid read")
            durations.append(time.monotonic() - before)
            nonempty += bool(rows)
            stop.wait(0.2)
        return durations, nonempty

    with ThreadPoolExecutor(max_workers=devices + readers) as pool:
        writers = [pool.submit(write, *t) for t in targets]
        queries = [pool.submit(read, i) for i in range(readers)]
        try:
            # The first batch describes the preceding full UTC second, not future samples.
            origin = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=1)
            start = time.monotonic()
            barrier.wait()
            writes = [w.result() for w in writers]
            elapsed = time.monotonic() - start
            stop.wait(max(0, seconds - elapsed))
        finally:
            stop.set()
        reads = [q.result() for q in queries]

    rows = stress._row_counts(sessions)
    expected = {(tenant, key): seconds * _BATCH for _, key in targets}
    accepted = sum(w[2] for w in writes)
    duplicates = sum(w[3] for w in writes)
    delays = [d for w in writes for d in w[1]]
    # A batch due at the beginning of second n has one second to commit.
    late = sum(t > 1 for t in delays)
    integrity = (rows == expected and accepted == sum(expected.values())
                 and duplicates == devices * _BATCH)
    observed = all(count > 0 for _, count in reads)
    report: dict[str, Any] = {
        "ok": integrity and observed and not late,
        "mode": "paced_simulation", "database": "temporary_sqlite",
        "devices": devices, "seconds": seconds, "readers": readers,
        "target_events_per_second": devices * _BATCH, "expected": sum(expected.values()),
        "accepted": accepted, "duplicates": duplicates, "stored": sum(rows.values()),
        "integrity": integrity, "readers_saw_data": observed,
        "write": _stats([t for w in writes for t in w[0]]),
        "query": _stats([t for times, _ in reads for t in times]),
        "scheduled_to_commit": _stats(delays), "late_batches": late,
        "max_lag_seconds": round(max(0, max(delays) - 1), 4),
        "last_commit_seconds": round(elapsed, 4),
    }
    if live_clock:
        final = seconds * _HZ - 1
        live = _live_count(sessions, tenant, targets, final, origin + timedelta(seconds=final / _HZ))
        report.update(live_clock=True, live_devices=live, snapshots_ok=live == devices,
                      ok=report["ok"] and live == devices)
    return report


def run(devices: int, seconds: int, readers: int) -> dict[str, Any]:
    if not (1 <= devices <= 10 and 2 <= seconds <= 3600 and 1 <= readers <= 4):
        raise ValueError("devices 1..10, seconds 2..3600, readers 1..4")
    with tempfile.TemporaryDirectory(prefix="fleet-concurrent-") as directory:
        with stress._sandbox(Path(directory), seconds * _BATCH) as url:
            with stress._local_sessions(url) as sessions:
                return _measure(sessions, devices, seconds, readers)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--devices", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--readers", type=int, default=2)
    args = parser.parse_args()
    try:
        report = run(args.devices, args.seconds, args.readers)
    except Exception as exc:
        report = {"ok": False, "error_type": type(exc).__name__}
    print(json.dumps(report, allow_nan=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

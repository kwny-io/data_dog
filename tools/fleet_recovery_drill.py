"""Accelerated, local-only Go2 collector recovery drill."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

TENANT = "recovery-drill"
STABLE_ID = "local-drill"
HZ = 5
JOINTS = 12
MAX_SECONDS = 60


class _LostAck(Exception):
    """Interrupt one real delivery after commit but before queue deletion."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Use --devices 1, 5 or 10 and --seconds 1..60.")


@contextmanager
def _drill_environment(**overrides):
    # Clearing all of os.environ drops empty values such as GIT_CONFIG_VALUE_0
    # from the native Windows environment inherited by later subprocesses.
    prefixes = ("DD_", "DATA_DOG_")
    saved = {k: v for k, v in os.environ.items() if k.startswith(prefixes)}
    try:
        for key in saved:
            del os.environ[key]
        os.environ.update(overrides)
        yield
    finally:
        for key in tuple(os.environ):
            if key.startswith(prefixes):
                del os.environ[key]
        os.environ.update(saved)


@contextmanager
def _sandbox(burst):
    # Set configuration before even importing the application. Ignore any external
    # databases, mirrors, handoff sources, signing configuration and live brokers.
    with TemporaryDirectory(prefix="fleet-drill-") as directory:
        root = Path(directory).resolve()
        with _drill_environment(
            DD_DATABASE_URL=f"sqlite:///{(root / 'telemetry.db').as_posix()}",
            DD_DATA_DIR=str(root),
            DD_FLEET_SPOOL_DIR=str(root / "queues"),
            DD_FLEET_SPOOL_MIB="32",
            DD_STATE_BACKEND="memory",
            DD_RATE_BACKEND="memory",
            DD_RATE_BURST=str(burst),
            DD_INVESTIGATE_ASYNC="0",
        ):
            from data_dog.state import factory
            from data_dog.storage import db

            # Isolate cached process state as well when invoked from a test runner.
            with (
                patch.multiple(db, _engine=None, _SessionLocal=None),
                patch.multiple(factory, _state=None, _rate=None),
            ):
                try:
                    from data_dog import plane_runtime as runtime

                    db.init_db()
                    with patch.object(runtime, "_state", runtime.ServiceState()):
                        yield
                finally:
                    db.reset_engine()
                    factory.reset_state_store()


@contextmanager
def _collector(keys, generation, totals):
    from data_dog.fleet.operations import claim
    from data_dog.fleet_worker import Collector
    from data_dog.storage.db import session_scope
    from data_dog.storage.models import FleetDevice
    from data_dog.stream.base import QueueSource

    worker = Collector(TENANT, f"edge-{generation}", spool_id=STABLE_ID)
    try:
        with session_scope(tenant_id=TENANT) as session:
            if generation:
                # Skip waiting for the previous process's lease to time out.
                session.query(FleetDevice).filter_by(
                    tenant_id=TENANT, owner=f"edge-{generation - 1}"
                ).update({"lease_until": 0})
            for key in keys:
                if not claim(session, TENANT, key, worker.node, 1, time.time()):
                    raise RuntimeError("lease not acquired")
                worker.sources[key] = (1, QueueSource(maxsize=1200))
        yield worker
    finally:
        try:
            for key in list(worker.sources):
                worker.drop(key)
            for field in totals:
                totals[field] += getattr(worker, field)
        finally:
            worker.spool.close()


def _push(worker, start, sequence):
    from data_dog.fleet_worker import low_state
    from data_dog.stream.base import StreamMessage

    frame = SimpleNamespace(
        tick=sequence,
        imu_state=SimpleNamespace(rpy=(0, 0, 0)),
        motor_state=[SimpleNamespace(temperature=40 + i, tau_est=1, q=0) for i in range(JOINTS)],
    )
    stamp = (start + timedelta(seconds=(sequence - 1) / HZ)).isoformat()
    for key, (_, source) in worker.sources.items():
        for event in low_state(frame, "3.2.1", stamp, sequence=sequence):
            source.push(StreamMessage({**event, "device_sn": key}, None))


def _readback(keys, frames):
    from data_dog.fleet.monitor import LEGS
    from data_dog.storage.db import session_scope
    from data_dog.storage.models import TelemetryEventRow as Row

    positions = {f"joint_motor.{leg}_{axis}" for leg in LEGS for axis in ("hip", "thigh", "knee")}
    remaining = {
        (key, seq, joint) for key in keys for seq in range(1, frames + 2) for joint in positions
    }
    ids = set()
    count = replayed = live = invalid = 0
    with session_scope(tenant_id=TENANT) as session:
        for row in session.query(Row).yield_per(512):
            count += 1
            ids.add(row.event_id)
            seq = row.metrics.get("_fleet_sequence")
            identity = row.device_sn, seq, row.component_ref
            flag = row.metrics.get("_fleet_replayed")
            if (
                row.tenant_id != TENANT
                or identity not in remaining
                or row.metrics.get("_fleet_revision") != 1
                or flag != int(seq <= frames)
            ):
                invalid += 1
            remaining.discard(identity)
            replayed += flag == 1
            live += flag == 0
    return dict(
        rows=count,
        unique=len(ids),
        replayed=replayed,
        live=live,
        missing=len(remaining),
        invalid=invalid,
    )


def _drill(devices, seconds):
    from data_dog.fleet.operations import Profile, claim, register
    from data_dog.storage.db import reset_engine, session_scope
    from data_dog.storage.models import TelemetryEventRow

    keys = []
    with session_scope(tenant_id=TENANT) as session:
        for i in range(devices):
            spec = Profile(serial=f"sim-{i}", channel="dds", source="simulation", enabled=True)
            keys.append(register(session, TENANT, spec).device_id)

    frames = seconds * HZ
    offline = frames * JOINTS * devices
    live = JOINTS * devices
    totals = dict(dropped=0, rejected=0, duplicates=0, accepted=0)
    start = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    with _collector(keys, 0, totals) as worker:
        for second in range(seconds):
            for tick in range(HZ):
                _push(worker, start, second * HZ + tick + 1)
            worker.consume(online=False)
        queued = worker.spool.status()["backlog"]
        with session_scope(tenant_id=TENANT) as session:
            offline_rows = session.query(TelemetryEventRow).count()

    order = {key: [] for key in keys}
    lost = 0
    repeated_ack = False
    with _collector(keys, 1, totals) as worker:
        restored = worker.spool.status()["backlog"]
        _push(worker, start, frames + 1)
        ack = worker.spool.ack

        def interrupt(pending):
            nonlocal lost, repeated_ack
            key = pending.events[0]["device_sn"]
            order[key].append(pending.replayed)
            if pending.replayed and key == keys[-1]:
                lost = len(pending.ids)
                raise _LostAck
            ack(pending)
            if not pending.replayed and key == keys[0]:
                before = worker.spool.status()["backlog"]
                ack(pending)
                repeated_ack = before == worker.spool.status()["backlog"]

        with patch.object(worker.spool, "ack", interrupt):
            try:
                worker.consume()
            except _LostAck:
                pass
        before_restart = worker.spool.status()["backlog"]

    # Verify the transaction survives disposal of all SQLite connections.
    reset_engine()
    with session_scope(tenant_id=TENANT) as session:
        committed = session.query(TelemetryEventRow).count()
    with _collector(keys, 2, totals) as worker:
        after_restart = worker.spool.status()["backlog"]
        turns = 0
        renewed = time.monotonic()
        while worker.spool.pending_devices() and turns < frames + 2:
            if time.monotonic() - renewed >= 10:
                with session_scope(tenant_id=TENANT) as session:
                    for key in keys:
                        if not claim(session, TENANT, key, worker.node, 1, time.time()):
                            raise RuntimeError("lease renewal failed")
                renewed = time.monotonic()
            worker.consume()
            turns += 1
            if worker.errors:
                break
        status = worker.spool.status()
        errors = dict(worker.errors)

    stored = _readback(keys, frames)
    checks = {
        "offline": queued == offline and offline_rows == 0,
        "stable_restart": restored == queued and before_restart == after_restart,
        "live_first": all(lanes == [False, True] for lanes in order.values()),
        "repeated_ack": repeated_ack,
        "lost_ack": lost > 0 and committed + before_restart == offline + live + lost,
        "deduplicated": lost == totals["duplicates"]
        and totals["accepted"] + lost == offline + live,
        "identity": stored["rows"] == stored["unique"] == offline + live and not stored["missing"],
        "flags": not stored["invalid"] and stored["live"] == live and stored["replayed"] == offline,
        "drained": not any(
            (
                errors,
                status["backlog"],
                status["quarantined"],
                status["quarantine_evicted"],
                totals["dropped"],
                totals["rejected"],
            )
        ),
    }
    totals["acknowledged_new"] = totals.pop("accepted")
    return dict(
        ok=all(checks.values()),
        devices=devices,
        seconds=seconds,
        hz=HZ,
        joints=JOINTS,
        expected_offline=offline,
        expected_live=live,
        queued=queued,
        restored=restored,
        committed_before_restart=committed,
        unacknowledged=lost,
        backlog_after_restart=after_restart,
        remaining=status["backlog"],
        quarantined=status["quarantined"],
        turns=turns,
        errors=errors,
        stored=stored,
        checks=checks,
        **totals,
    )


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--devices", choices=(1, 5, 10), type=int, default=1)
    parser.add_argument("--seconds", type=int, default=10, help="simulated offline seconds (1..60)")
    parser.add_argument("--json", action="store_true")
    try:
        opts = parser.parse_args(args)
        if not 1 <= opts.seconds <= MAX_SECONDS:
            parser.error("invalid duration")
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2

    try:
        # The simulated interval consumes no wall time. Allow its whole per-device burst.
        with _sandbox((opts.seconds * HZ + 1) * JOINTS):
            result = _drill(opts.devices, opts.seconds)
    except Exception as exc:
        result = {"ok": False, "error": type(exc).__name__}
    print(json.dumps(result, indent=None if opts.json else 2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    raise SystemExit(main())

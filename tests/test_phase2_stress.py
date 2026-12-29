"""Small, single-process SQLite runs. No real database or collector is required."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def stress(monkeypatch, tmp_path):
    script = Path(__file__).resolve().parents[1] / "tools" / "fleet_stress.py"
    spec = importlib.util.spec_from_file_location("fleet_stress", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'unused.db').as_posix()}")
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "unused-spool"))
    monkeypatch.setenv("DD_STATE_BACKEND", "memory")
    monkeypatch.setenv("DD_RATE_BACKEND", "memory")
    monkeypatch.setenv("DD_RATE_BURST", "1")
    monkeypatch.setenv("DD_API_KEY", "test-secret")
    monkeypatch.setenv("DATA_DOG_VENDOR", "test-secret")

    def deny(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(socket.socket, "connect", deny)
    return module


def _json(stress, capsys, *argv, code=0):
    assert stress.main([*argv, "--json"]) == code
    out, err = capsys.readouterr()
    assert not err
    for private in ("test-secret", "private.invalid", "sqlite://", "postgresql://", "unused.db"):
        assert private not in out
    result = json.loads(out)
    assert result["ok"] is (code == 0)
    return result


def test_standalone_cli_creates_tables_in_fresh_process(tmp_path):
    # In-process tests can inherit registered ORM tables from other test modules.
    script = Path(__file__).resolve().parents[1] / "tools" / "fleet_stress.py"
    run = subprocess.run(
        [sys.executable, str(script), "--seconds", "1", "--hz", "1", "--json"],
        cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=60,
    )
    assert run.returncode == 0, run.stdout
    report = json.loads(run.stdout)
    assert report["ok"] is True
    assert report["accepted"] == report["rows"] == report["replay"]["duplicates"] == 12
    assert report["replay"]["accepted"] == 0


@pytest.mark.parametrize(("devices", "seconds"), [(1, 10), (5, 1), (10, 1)])
def test_committed_ingestion_and_full_replay(stress, capsys, devices, seconds):
    report = _json(stress, capsys, "--devices", str(devices), "--seconds", str(seconds))
    total = devices * seconds * 5 * 12
    assert report["mode"] == "accelerated_simulation"
    assert report["database"] == "temporary_sqlite"
    assert "不能证明持续生产容量" in report["note"]
    assert report["simulated_seconds"] == seconds
    assert report["hz"] == 5 and report["joints"] == 12
    assert report["target_events_per_second"] == devices * 60
    assert report["target_events"] == report["accepted"] == report["rows"] == total
    assert all(report["checks"].values())
    assert report["duplicates"] == 0
    assert report["batch_count"] == devices * seconds
    assert report["elapsed_seconds"] > 0
    assert report["throughput_events_per_second"] == round(total / report["elapsed_seconds"], 2)
    assert report["batch_p95_ms"] > 0
    replay = report["replay"]
    assert replay["ok"] is True
    assert replay["accepted"] == 0 and replay["duplicates"] == total
    assert replay["rows"] == total and replay["batch_count"] == report["batch_count"]


def test_isolation_and_real_joint_rows_across_runs(stress, tmp_path, monkeypatch):
    from data_dog.service import runtime
    from data_dog.state import factory
    from data_dog.storage import db
    from data_dog.storage.models import FleetDevice, TelemetryEventRow

    original = stress._row_counts
    previous = runtime._state, factory._state, factory._rate, db._engine
    paths = []
    sentinel = os.environ["DD_DATABASE_URL"]
    spool = os.environ["DD_FLEET_SPOOL_DIR"]
    monkeypatch.setenv("DD_RATE_BACKEND", "redis")
    monkeypatch.setenv("DD_STATE_BACKEND", "postgres")

    def inspect(sessions):
        with sessions() as session:
            engine = session.get_bind()
            assert engine.dialect.name == "sqlite"
            path = Path(engine.url.database)
            assert path.is_file() and path.parent.parent == tmp_path
            assert os.environ["DD_DATABASE_URL"] == f"sqlite:///{path.as_posix()}"
            assert Path(os.environ["DD_FLEET_SPOOL_DIR"]).parent == path.parent
            assert "DD_API_KEY" not in os.environ and "DATA_DOG_VENDOR" not in os.environ
            assert session.query(FleetDevice).one().source == "simulation"
            rows = session.query(TelemetryEventRow).all()
            assert len(rows) == len({r.event_id for r in rows}) == 24
            assert len({r.component_ref for r in rows}) == 12
            assert len({r.occurred_at for r in rows}) == 2
            paths.append(path)
        return original(sessions)

    monkeypatch.setattr(stress, "_row_counts", inspect)
    for _ in range(2):
        result = stress._run(stress._parse(["--seconds", "1", "--hz", "2"]))
        assert result["ok"]
        assert not paths[-1].parent.exists()
        assert os.environ["DD_DATABASE_URL"] == sentinel
        assert os.environ["DD_FLEET_SPOOL_DIR"] == spool
        assert os.environ["DD_API_KEY"] == os.environ["DATA_DOG_VENDOR"] == "test-secret"
        assert (
            os.environ["DD_RATE_BACKEND"] == "redis"
            and os.environ["DD_STATE_BACKEND"] == "postgres"
        )
        assert (runtime._state, factory._state, factory._rate, db._engine) == previous
    assert paths[0] == paths[1] and paths[2] == paths[3] and paths[0] != paths[2]
    assert not (tmp_path / "unused.db").exists() and not Path(spool).exists()


def test_batch_shape_timestamps_and_p95(stress):
    events = stress._events("a", 1, 5)
    assert events == stress._events("a", 1, 5)
    assert len({e["event_id"] for e in events + stress._events("b", 1, 5)}) == 120
    assert events[0]["occurred_at"].endswith("01.000000+00:00")
    assert events[-1]["occurred_at"].endswith("01.800000+00:00")
    assert all(json.loads(e["payload_inline"])["simulation"] for e in events)
    assert len(stress._events("a", 0, 20)) == 240
    assert stress._p95_ms([n * 1_000_000 for n in range(20, 0, -1)]) == 19
    assert stress._p95_ms([123_000]) == 0.123


@pytest.mark.parametrize(
    "options",
    [
        ["--devices", "0"],
        ["--devices", "2"],
        ["--devices", "11"],
        ["--seconds", "0"],
        ["--seconds", "61"],
        ["--seconds", "1.5"],
        ["--seconds", "-1"],
        ["--hz", "0"],
        ["--hz", "21"],
        ["--devices", "10", "--seconds", "60", "--hz", "6"],
        ["--database-url", "postgresql://test-secret@private.invalid/site"],
        ["--seconds", "test-secret"],
    ],
)
def test_bounds_and_no_database_override(stress, capsys, monkeypatch, options):
    monkeypatch.setattr(stress, "_run", lambda _: pytest.fail("must fail before opening a DB"))
    assert _json(stress, capsys, *options, code=2)["error"]


@pytest.mark.parametrize("problem", ["first", "replay", "device", "rows", "added_on_replay"])
def test_discrepancies_fail_closed(stress, capsys, monkeypatch, problem):
    send = stress._send
    counts = stress._row_counts

    def inaccurate_response(*args):
        result = send(*args)
        if problem == "first" and not result["duplicates"]:
            result["accepted"] -= 1
        if problem == "replay" and result["duplicates"]:
            result["duplicates"] -= 1
        return result

    reads = 0

    def inaccurate_counts(sessions):
        nonlocal reads
        reads += 1
        rows = counts(sessions)
        key = next(iter(rows))
        if problem == "device":
            rows["stress", "unexpected"] = rows.pop(key)
        if problem == "rows":
            rows[key] -= 1
        if problem == "added_on_replay" and reads == 2:
            rows[key] += 1
        return rows

    monkeypatch.setattr(stress, "_send", inaccurate_response)
    monkeypatch.setattr(stress, "_row_counts", inaccurate_counts)
    result = _json(stress, capsys, "--seconds", "1", "--hz", "1", code=1)
    assert result["target_events"] == 12
    assert not all(result["checks"].values())
    if problem == "added_on_replay":
        assert not result["checks"]["rows_unchanged"]
    if problem != "first":
        assert not result["replay"]["ok"]


def test_safe_failure_and_cleanup(stress, capsys, tmp_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("postgresql://user:test-secret@private.invalid/site")

    monkeypatch.setattr(stress, "_measure", fail)
    assert _json(stress, capsys, code=1)["error"]
    assert stress.main([]) == 1
    out, err = capsys.readouterr()
    assert not out and "失败" in err and "test-secret" not in err and "private.invalid" not in err
    assert os.environ["DD_API_KEY"] == "test-secret"
    assert not list(tmp_path.glob("fleet-stress-*"))


def test_chinese_output(stress, capsys):
    assert stress.main(["--seconds", "1"]) == 0
    out, err = capsys.readouterr()
    assert not err and "加速仿真" in out and "落库 60 行" in out and "批写 p95" in out
    assert "test-secret" not in out
    assert stress.main(["--url", "test-secret"]) == 2
    out, err = capsys.readouterr()
    assert not out and "参数" in err and "test-secret" not in err

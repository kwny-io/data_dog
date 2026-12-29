"""Offline checks for the disposable PG runner and the live telemetry schedule."""
import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url


@pytest.fixture
def tool(monkeypatch):
    # Full collection can also expose src/data_dog/tools as a top-level package.
    path = Path(__file__).resolve().parents[1] / "tools" / "fleet_concurrent_pg.py"
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location("pg_concurrent_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_generated_app_credentials_and_loopback_are_used(tool, tmp_path, monkeypatch):
    monkeypatch.setenv("UNRELATED_EMPTY_SETTING", "")
    for key in ("DD_DATABASE_URL", "DD_TEST_PG_URL", "PGHOSTADDR", "PGSERVICE", "PGPASSWORD"):
        monkeypatch.setenv(key, "site-secret")
    drill = tool.pg.Drill(tmp_path, tmp_path)
    drill.env["PGPORT"] = "12345"
    with tool._local_only(drill, 60) as url:
        assert os.environ["UNRELATED_EMPTY_SETTING"] == ""
        assert "site-secret" not in os.environ.values()
        assert os.environ["DD_DATABASE_URL"] == url
        assert os.environ["PYTHON_DOTENV_DISABLED"] == "1"
        assert os.environ["DD_RATE_BACKEND"] == os.environ["DD_STATE_BACKEND"] == "memory"
        target = make_url(url)
        assert target.host == "127.0.0.1" and target.port == 12345
        assert target.database == "pilot" and target.username == tool.pg.APP
        assert target.password == drill.passwords[tool.pg.APP]
    assert os.environ["DD_DATABASE_URL"] == os.environ["PGHOSTADDR"] == "site-secret"
    assert os.environ["UNRELATED_EMPTY_SETTING"] == ""


def test_refuses_a_cached_engine_before_opening_a_session(tool, monkeypatch):
    from data_dog.storage import db

    monkeypatch.setattr(db, "get_engine", lambda: SimpleNamespace(url=make_url("sqlite://")))
    monkeypatch.setattr(db, "session_scope", lambda **kwargs: pytest.fail("unexpected connection"))
    with pytest.raises(ValueError):
        tool._exercise(SimpleNamespace(devices=1), None, "postgresql://localhost/pilot", {})


@pytest.mark.parametrize("unique,late,ok", [(120, 0, True), (119, 0, False), (120, 1, False)])
def test_duplicate_or_late_batches_fail_even_with_full_counts(tool, monkeypatch, unique, late, ok):
    from data_dog.storage import db

    url = "postgresql+psycopg://pilot_app@127.0.0.1:12345/pilot"
    drill = SimpleNamespace(env={"PGPORT": "12345"})
    args = SimpleNamespace(devices=1, seconds=2, readers=2, live_clock=True)
    checks = iter([(tool.pg.APP, "pilot", 12345, True, True), (unique, 120)])
    reset = []

    @contextmanager
    def scope(*, tenant_id):
        assert tenant_id == "rehearsal-1"
        yield SimpleNamespace(scalar=lambda stmt: 0, execute=lambda *a: SimpleNamespace(one=checks.__next__))

    def measure(sessions, devices, seconds, readers, *, tenant, live_clock):
        assert (devices, seconds, readers, tenant, live_clock) == (1, 2, 2, "rehearsal-1", True)
        return {"ok": late == 0, "integrity": True, "expected": 120, "late_batches": late}

    monkeypatch.setattr(db, "get_engine", lambda: SimpleNamespace(url=make_url(url)))
    monkeypatch.setattr(db, "session_scope", scope)
    monkeypatch.setattr(db, "reset_engine", lambda: reset.append(True))
    monkeypatch.setattr(tool.load, "_measure", measure)
    report = {}
    tool._exercise(args, drill, url, report)
    assert report["ok"] is ok and report["integrity"] == (unique == 120)
    assert report["unique"] == unique and report["late_batches"] == late
    assert report["database"] == "temporary_postgresql" and reset == [True]


def test_cli_rejects_bad_options_and_redacts_failures(tool, monkeypatch, capsys):
    def fail(args, report):
        assert (args.devices, args.seconds, args.readers, args.live_clock) == (3, 60, 2, False)
        report.update(ok=True, stage="cleanup")
        raise RuntimeError("private-credentials")

    for key, value in [("--devices", "2"), ("--seconds", "1"), ("--readers", "5"),
                       ("--url", "private-dsn")]:
        assert tool.main(["--pg-bin", ".", key, value]) == 1
        out, err = capsys.readouterr()
        assert not err and "private" not in out and json.loads(out)["error_type"] == "ValueError"
    monkeypatch.setattr(tool, "_run", fail)
    assert tool.main(["--pg-bin", "."]) == 1
    out, err = capsys.readouterr()
    assert not err and "private" not in out
    assert json.loads(out)["stage"] == "cleanup" and json.loads(out)["ok"] is False


@pytest.mark.parametrize("corrupt", [False, True])
def test_live_clock_requires_every_joint_to_reach_the_final_sequence(tool, tmp_path, monkeypatch, corrupt):
    from data_dog.storage.models import FleetMonitor

    load = tool.load
    stress = load.stress
    original = stress._START
    tenant = "fixture"
    audit = load._live_count

    def stale_joint(sessions, tenant, targets, last_sequence, last_time):
        with sessions.begin() as s:
            checkpoint = s.get(FleetMonitor, (tenant, targets[0][1]))
            snap = checkpoint.snapshot
            joint = stress._JOINTS[0]
            stale = {**snap["joints"][joint], "sequence": last_sequence - 1}
            checkpoint.snapshot = {**snap, "joints": {**snap["joints"], joint: stale}}
        return audit(sessions, tenant, targets, last_sequence, last_time)

    if corrupt:
        monkeypatch.setattr(load, "_live_count", stale_joint)
    with stress._sandbox(tmp_path, 60000) as url, stress._local_sessions(url) as sessions:
        result = load._measure(sessions, 2, 2, 1, tenant=tenant, live_clock=True)
    assert stress._START == original
    assert result["integrity"] and result["stored"] == 240 and result["duplicates"] == 120
    assert result["live_devices"] == (1 if corrupt else 2)
    assert result["snapshots_ok"] == (not corrupt)
    assert result["ok"] == (not corrupt and result["late_batches"] == 0)

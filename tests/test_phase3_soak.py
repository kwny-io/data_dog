"""One process, no network. All writes are to disposable SQLite files."""

import json
import os
import socket
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def soak(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import fleet_soak

    def no_network(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'unused.db').as_posix()}")
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "unused-spool"))
    monkeypatch.setenv("DD_API_KEY", "hidden-token")
    monkeypatch.setenv("DD_RATE_BURST", "1")
    yield fleet_soak
    assert not (tmp_path / "unused.db").exists()
    assert not (tmp_path / "unused-spool").exists()
    assert not list(tmp_path.glob("fleet-soak-*"))
    assert os.environ["DD_API_KEY"] == "hidden-token"
    assert os.environ["DD_DATABASE_URL"].endswith("unused.db")
    assert os.environ["DD_FLEET_SPOOL_DIR"] == str(tmp_path / "unused-spool")


def run(soak, capsys, *args, code=0):
    assert soak.main([*args, "--json"]) == code
    out, err = capsys.readouterr()
    assert not err and len(out.splitlines()) == 1
    for secret in ("hidden-token", "unused.db", "private.invalid", "sqlite://", "postgresql://"):
        assert secret not in out
    result = json.loads(out)
    assert result["ok"] is (code == 0)
    for key in ("simulated_seconds", "expected", "stored", "duplicates", "missing", "restarts"):
        assert type(result[key]) is int
    assert type(result["elapsed_seconds"]) is float
    assert result["mode"] in {"accelerated", "realtime"}
    return result


def test_reopen_committed_database_and_continue(soak, capsys, tmp_path, monkeypatch):
    local = soak.stress._local_sessions
    engines = []

    @contextmanager
    def sessions(url):
        with local(url) as factory:
            with factory() as session:
                engines.append(session.get_bind())
            yield factory

    monkeypatch.setattr(soak.stress, "_local_sessions", sessions)
    report = run(soak, capsys, "--seconds", "2")
    assert len(engines) == 2 and engines[0] is not engines[1]
    assert engines[0].url == engines[1].url
    assert engines[0].dialect.name == "sqlite"
    assert Path(engines[0].url.database).parent.parent == tmp_path
    assert report["mode"] == "accelerated" and report["simulated_seconds"] == 2
    assert report["expected"] == report["accepted"] == report["stored"] == report["unique"] == 120
    assert (
        report["rows_before_restart"]
        == report["rows_after_restart"]
        == report["rows_after_replay"]
        == 60
    )
    assert report["restarts"] == 1 and report["duplicates"] == report["replayed"] == 60
    assert report["replay_accepted"] == report["missing"] == report["invalid"] == 0
    assert len(report["missing_by_joint"]) == 12 and not any(report["missing_by_joint"].values())
    assert report["audit_complete"] and all(report["checks"].values())


def test_realtime_deadlines_and_one_second_restart(soak, capsys, monkeypatch):
    clock = [100.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    # Only replace the CLI scheduler. The real ingestion path still uses its own clock.
    monkeypatch.setattr(soak, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    report = run(soak, capsys, "--seconds", "1", "--realtime")
    assert waits == pytest.approx([0.2] * 5)
    assert report["mode"] == "realtime" and report["elapsed_seconds"] == 1.0
    assert report["duplicates"] == 12 and report["rows_before_restart"] == 24
    assert report["restarts"] == 1 and report["stored"] == 60


def test_long_stream_only_generates_current_second(soak, monkeypatch):
    calls = []
    events = soak.stress._events

    def one_second(serial, second, hz):
        assert second < 2
        calls.append(second)
        return events(serial, second, hz)

    monkeypatch.setattr(soak.stress, "_events", one_second)
    batches = soak._batches(86400, True)
    assert not calls
    for _ in range(5):
        assert len(next(batches)) == 12
    assert calls == [0]
    assert next(batches)[0]["sequence"] == 5
    assert calls == [0, 1]


@pytest.mark.parametrize("fault", ["sequence", "time", "duplicate_id"])
def test_equal_totals_cannot_hide_corruption(soak, capsys, monkeypatch, fault):
    audit = soak._audit

    def corrupt(sessions, key, frames):
        from data_dog.storage.models import TelemetryEventRow as Row

        with sessions.begin() as session:
            first, second = session.query(Row).order_by(Row.component_ref, Row.occurred_at).limit(2)
            if fault == "sequence":
                second.metrics = {**second.metrics, "_fleet_sequence": 0}
            elif fault == "time":
                second.occurred_at = first.occurred_at
            else:
                # Same event identity in different ingestion-day partitions.
                second.event_id = first.event_id
                second.created_day = first.created_day + 1
        return audit(sessions, key, frames)

    monkeypatch.setattr(soak, "_audit", corrupt)
    report = run(soak, capsys, "--seconds", "2", code=1)
    assert report["stored"] == report["expected"] == 120
    if fault == "duplicate_id":
        assert report["unique"] == 119 and not report["checks"]["unique"]
    else:
        assert report["unique"] == 120
        assert report["invalid"] == report["missing"] == 1
        assert sum(report["missing_by_joint"].values()) == 1
        assert not report["checks"]["continuity"]


def test_wrong_replay_receipt_fails_even_with_correct_rows(soak, capsys, monkeypatch):
    original = soak._submit

    def wrong_receipt(*args):
        result = original(*args)
        if result["duplicates"]:
            result.update(accepted=1, duplicates=result["duplicates"] - 1)
        return result

    monkeypatch.setattr(soak, "_submit", wrong_receipt)
    report = run(soak, capsys, "--seconds", "2", code=1)
    assert report["stored"] == report["unique"] == report["expected"]
    assert report["replay_accepted"] == 1 and not report["checks"]["replay"]


@pytest.mark.parametrize(
    "args",
    [
        ["--seconds", "0"],
        ["--seconds", "-1"],
        ["--seconds", "86401"],
        ["--seconds", "0.2"],
        ["--seconds", "hidden-token"],
        ["--seconds"],
        ["--url", "postgresql://hidden-token@private.invalid/db"],
    ],
)
def test_reject_before_opening_db(soak, capsys, monkeypatch, args):
    monkeypatch.setattr(soak, "_run", lambda _: pytest.fail("unexpected run"))
    report = run(soak, capsys, *args, code=2)
    assert not report["audit_complete"] and report["error"]


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (RuntimeError("hidden-token@private.invalid"), 1),
        (KeyboardInterrupt(), 130),
    ],
)
def test_midrun_failure_cleanup_and_redaction(soak, capsys, monkeypatch, exc, code):
    def fail(*args):
        raise exc

    monkeypatch.setattr(soak, "_submit", fail)
    report = run(soak, capsys, "--seconds", "2", code=code)
    assert report["error"] and not report["audit_complete"] and report["missing"] == 120


def test_chinese_summary_ends_with_json(soak, capsys):
    assert soak.main(["--seconds", "1"]) == 0
    out, err = capsys.readouterr()
    assert not err and "加速仿真" in out and "hidden-token" not in out
    assert json.loads(out.splitlines()[-1])["ok"] is True


@pytest.mark.parametrize(
    ("observed", "failed_check"),
    [((60, 59, 59), "restart"), ((60, 60, 61), "replay")],
)
def test_reconnect_row_counts_with_correct_replay_receipt(soak, capsys, monkeypatch, observed, failed_check):
    # Inject only the three snapshots: before close, after reconnect and after replay.
    counts = iter(observed)
    monkeypatch.setattr(soak, "_count", lambda sessions: next(counts))
    report = run(soak, capsys, "--seconds", "2", code=1)
    assert report["audit_complete"] and report["stored"] == report["unique"] == 120
    assert report["duplicates"] == report["replayed"] == 60 and report["replay_accepted"] == 0
    assert {name for name, passed in report["checks"].items() if not passed} == {failed_check}

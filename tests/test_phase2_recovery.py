"""Single-process, synthetic collector drill. No DDS participant or broker."""

import importlib.util
import json
import os
import tempfile
from pathlib import Path

import pytest

from data_dog.fleet_spool import FleetSpool


@pytest.fixture
def drill(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "tools" / "fleet_recovery_drill.py"
    spec = importlib.util.spec_from_file_location("fleet_recovery_drill", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    guard = tmp_path / "unused"
    env = {
        "DD_DATABASE_URL": f"sqlite:///{(guard / 'unused.db').as_posix()}",
        "DD_FLEET_SPOOL_DIR": str(guard),
        "DD_FLEET_MIRROR_DIR": str(guard),
        "DD_FLEET_HANDOFF_DIR": str(guard),
        "DD_FLEET_HANDOFF_FROM": "unused",
        "DD_FLEET_CAPACITY": "invalid",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    yield module
    assert all(os.environ.get(key) == value for key, value in env.items())
    assert not list(tmp_path.iterdir())


def test_drill_environment_leaves_unrelated_keys_untouched(drill, monkeypatch):
    monkeypatch.setenv("UNRELATED_EMPTY_OPTION", "")
    original = os.unsetenv
    removed = []

    def record(key):
        removed.append(os.fsdecode(key))
        original(key)

    monkeypatch.setattr(os, "unsetenv", record)
    with pytest.raises(RuntimeError), drill._drill_environment(DD_DATABASE_URL="local"):
        assert os.environ["DD_DATABASE_URL"] == "local"
        assert "DD_FLEET_HANDOFF_DIR" not in os.environ
        raise RuntimeError("interrupted drill")
    assert "UNRELATED_EMPTY_OPTION" not in removed
    assert "DD_FLEET_HANDOFF_DIR" in os.environ


def invoke(drill, capsys, *args, code=0):
    assert drill.main([*args, "--json"]) == code
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(("devices", "seconds"), [(1, 10), (5, 1), (10, 1)])
def test_lossless_restart_and_duplicate_retry(drill, capsys, devices, seconds):
    result = invoke(drill, capsys, "--devices", str(devices), "--seconds", str(seconds))
    assert result["ok"] and all(result["checks"].values())
    offline = devices * seconds * 5 * 12
    live = devices * 12
    assert result["queued"] == result["restored"] == offline
    assert result["committed_before_restart"] == devices * 48
    assert result["duplicates"] == result["unacknowledged"] == 36
    assert result["acknowledged_new"] + result["duplicates"] == offline + live
    assert result["backlog_after_restart"] == offline - 36 * (devices - 1)
    assert result["remaining"] == result["quarantined"] == result["dropped"] == 0
    assert result["stored"] == {
        "rows": offline + live,
        "unique": offline + live,
        "live": live,
        "replayed": offline,
        "missing": 0,
        "invalid": 0,
    }


def test_drop_cannot_pass_just_because_the_queue_drained(drill, capsys, monkeypatch):
    append = FleetSpool.append

    def drop_first(self, key, revision, events):
        monkeypatch.setattr(FleetSpool, "append", append)
        return 1 + append(self, key, revision, events[1:])

    monkeypatch.setattr(FleetSpool, "append", drop_first)
    result = invoke(drill, capsys, "--seconds", "1", code=1)
    assert not result["ok"] and not result["checks"]["identity"]
    assert result["remaining"] == 0
    assert result["dropped"] == result["stored"]["missing"] == 1


def test_real_time_flag_on_replayed_rows_fails_readback(drill, capsys, monkeypatch):
    from data_dog import fleet_worker

    ingest = fleet_worker.ingest

    def lose_flag(*args, **kwargs):
        kwargs["replayed"] = False
        return ingest(*args, **kwargs)

    monkeypatch.setattr(fleet_worker, "ingest", lose_flag)
    result = invoke(drill, capsys, "--seconds", "1", code=1)
    assert result["checks"]["identity"] and not result["checks"]["flags"]
    assert result["stored"]["invalid"] == 60
    assert result["stored"]["replayed"] == 0


@pytest.mark.parametrize(
    "args",
    [
        ("--devices", "2"),
        ("--seconds", "0"),
        ("--seconds", "61"),
        ("--seconds", "1.5"),
    ],
)
def test_invalid_options_are_rejected_before_setup(drill, capsys, args, monkeypatch):
    monkeypatch.setattr(drill, "_sandbox", lambda _: pytest.fail("sandbox should not start"))
    assert invoke(drill, capsys, *args, code=2)["ok"] is False

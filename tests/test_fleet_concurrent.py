"""Paced simulation checks, including a successful write that missed its deadline."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "fleet_concurrent.py"


@pytest.fixture
def load_tool(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("concurrent_probe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fresh_cli_uses_temp_database_and_reads_while_writing(tmp_path, monkeypatch):
    existing = tmp_path / "untouched.db"
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{existing.as_posix()}")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--devices", "2", "--seconds", "2", "--readers", "2"],
        cwd=tmp_path, capture_output=True, timeout=90,
    )
    report = json.loads(result.stdout)
    assert not existing.exists()
    assert report["integrity"] and report["readers_saw_data"]
    assert report["stored"] == report["expected"] == report["accepted"] == 240
    assert report["duplicates"] == 120
    assert report["query"]["count"] >= 2
    assert report["write"]["count"] == 4
    # A shared runner may miss a one-second deadline. It must report the miss.
    assert report["ok"] == (report["late_batches"] == 0) == (result.returncode == 0)


def test_nearest_rank_and_input_limits(load_tool):
    assert load_tool._stats([i / 1000 for i in range(100, 0, -1)]) == {
        "p95_ms": 95, "p99_ms": 99, "count": 100,
    }
    for settings in [(0, 60, 1), (11, 2, 1), (1, 3601, 1), (1, 1, 2), (1, 2, 0), (1, 2, 5)]:
        with pytest.raises(ValueError):
            load_tool.run(*settings)


def test_late_writes_are_not_reported_as_sustainable(load_tool, monkeypatch):
    import time

    from data_dog.fleet import operations

    original = operations.ingest
    first = True

    def slow_first(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            time.sleep(1.05)
        return original(*args, **kwargs)

    monkeypatch.setattr(operations, "ingest", slow_first)
    report = load_tool.run(1, 2, 1)
    assert report["integrity"] and not report["ok"]
    assert report["late_batches"] >= 1 and report["max_lag_seconds"] > 0

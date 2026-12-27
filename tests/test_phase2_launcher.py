"""The local launcher exposes just the two fixed offline drills."""
import importlib.util
import json
import subprocess
import threading
from http.client import HTTPConnection
from pathlib import Path

import pytest


@pytest.fixture()
def launcher():
    path = Path(__file__).resolve().parents[1] / "tools" / "launcher.py"
    spec = importlib.util.spec_from_file_location("local_drills", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_drill_origin_allowlist_and_concurrency(launcher, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def exercise(kind, count):
        assert (kind, count) == ("recovery", 5)
        started.set()
        assert release.wait(10)
        return {"state": "passed"}

    monkeypatch.setattr(launcher, "run_drill", exercise)
    with launcher.Launcher(0) as server:
        helper = threading.Thread(target=server.serve_forever, daemon=True)
        helper.start()

        def call(path, *, origin=True, method="POST"):
            headers = {}
            if origin:
                headers = {"Origin": f"http://127.0.0.1:{server.server_port}", "X-Data-Dog": "launcher"}
            conn = HTTPConnection(launcher.HOST, server.server_port, timeout=5)
            try:
                conn.request(method, path, headers=headers)
                res = conn.getresponse()
                return res.status, json.loads(res.read() or b"{}")
            finally:
                conn.close()

        try:
            assert call("/drills", method="GET") == (200, {"state": "idle"})
            assert call("/drills/stress/10", origin=False)[0] == 403
            for bad in ("stress/99", "recovery/1?extra=yes", "other/1", "stress/1/extra"):
                assert call("/drills/" + bad)[0] == 404
            assert call("/drills/stress/1", method="GET")[0] == 404
            assert call("/drills/recovery/5")[0] == 202
            assert started.wait(5)
            code, busy = call("/drills/stress/1")
            assert code == 409 and busy["state"] == "running"
            assert busy["kind"] == "recovery" and busy["devices"] == 5
        finally:
            release.set()
            server.shutdown()
            helper.join()


@pytest.mark.parametrize("kind", ["recovery", "stress"])
def test_fixed_commands_isolated_and_filtered(launcher, monkeypatch, kind):
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", "private")
    monkeypatch.setenv("DD_DATABASE_URL", "private")
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", "private")
    expected = 300 if kind == "stress" else 312
    report = dict(ok=True, target_events=300, rows=300, accepted=300, replay={"duplicates": 300},
                  throughput_events_per_second=240, batch_p95_ms=5.7, queued=300, dropped=0,
                  remaining=0, duplicates=36, stored=dict(rows=312, live=12, replayed=300),
                  debug="private")
    work = []

    def run(cmd, *, cwd, env, **kwargs):
        work.append(cwd)
        assert cwd.is_dir() and cwd != launcher.ROOT
        assert Path(cmd[1]) == launcher.ROOT / "tools" / launcher.DRILLS[kind]
        assert cmd[2:] == ["--devices", "1", "--seconds", "5", "--json"]
        assert "DD_IM_WEBHOOK_URL" not in env and env["DD_NOTIFY_ENABLED"] == "0"
        assert env["DD_DATABASE_URL"] == "sqlite:///" + (cwd / "drill.db").as_posix()
        assert Path(env["DD_FLEET_SPOOL_DIR"]).parent == cwd
        assert kwargs["timeout"] == 180 and not kwargs.get("shell")
        return subprocess.CompletedProcess(cmd, 0, json.dumps(report).encode())

    monkeypatch.setattr(launcher.subprocess, "run", run)
    outcome = launcher.run_drill(kind, 1)
    assert outcome["state"] == "passed" and outcome["metrics"]["rows"] == expected
    assert "private" not in json.dumps(outcome)
    assert not work[0].exists()
    report["ok"] = False
    assert launcher.run_drill(kind, 1)["state"] == "failed"


def test_timeout_and_missing_results_fail_closed(launcher, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("private", 180)

    monkeypatch.setattr(launcher.subprocess, "run", slow)
    task = launcher.Drill()
    task._work("stress", 1)
    assert task.status()["state"] == "failed" and "private" not in str(task.status())
    with pytest.raises(ValueError):
        launcher.drill_metrics("stress", {"ok": True, "accepted": 300})

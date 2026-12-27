"""Only fixed, offline single-device runs can be started by the picker."""
import importlib.util
import json
import subprocess
import threading
from http.client import HTTPConnection
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def launcher():
    spec = importlib.util.spec_from_file_location("trial_launcher", ROOT / "tools/launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def sample():
    return json.loads((ROOT / "web/lib/single-trial-example.json").read_bytes())


def test_portable_export_is_allowlisted_and_isolated(launcher, sample, monkeypatch):
    expected = json.loads(json.dumps(sample))
    sample["private"] = "redact"
    sample["cases"][1]["path"] = "redact"
    sample["soak"]["stderr"] = "redact"
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", "redact")
    monkeypatch.setenv("DD_DATABASE_URL", "redact")

    def run(cmd, *, cwd, env, **kwargs):
        assert Path(cmd[1]) == ROOT / "tools/fleet_single_trial.py"
        assert cmd[2:] == ["--seconds", "10", "--soak-seconds", "30", "--json"]
        assert cwd != ROOT and kwargs["timeout"] == 180 and not kwargs.get("shell")
        assert "DD_IM_WEBHOOK_URL" not in env and env["DD_NOTIFY_ENABLED"] == "0"
        assert env["DD_DATABASE_URL"] == "sqlite:///" + (cwd / "drill.db").as_posix()
        return subprocess.CompletedProcess(cmd, 0, json.dumps(sample).encode())

    monkeypatch.setattr(launcher.subprocess, "run", run)
    result = launcher.run_drill("trial", 1)
    assert result["state"] == "passed" and result["trial"] == expected
    assert result["metrics"] == {"checks": 4, "rows": 1800, "restarts": 1}
    assert "redact" not in json.dumps(result)
    with pytest.raises(ValueError):
        launcher.run_drill("trial", 5)


def test_reject_malformed_or_inconsistent_results(launcher, sample):
    for patch in [{"source": "live"}, {"cases": []}, {"ok": False}, {"soak": None}]:
        with pytest.raises(ValueError):
            launcher.trial_outcome({**sample, **patch}, 0)
    with pytest.raises(ValueError):
        launcher.trial_outcome(sample, 1)
    sample["cases"][0]["clock_errors"] = "private"
    with pytest.raises(ValueError):
        launcher.trial_outcome(sample, 0)
    sample["cases"][0].update(clock_errors=1, ok=False)
    sample["ok"] = False
    assert launcher.trial_outcome(sample, 1)["state"] == "failed"


def test_picker_limits_trial_to_one_device(launcher, monkeypatch):
    with launcher.Launcher(0) as server:
        requests = []

        def start(kind, count):
            requests.append((kind, count))
            return 202, {"state": "running"}

        monkeypatch.setattr(server.drill, "start", start)
        helper = threading.Thread(target=server.serve_forever, daemon=True)
        helper.start()
        try:
            for suffix, expected in [("5", 404), ("10", 404), ("1?extra", 404), ("1", 202)]:
                conn = HTTPConnection(launcher.HOST, server.server_port, timeout=10)
                try:
                    conn.request("POST", "/drills/trial/" + suffix, headers={
                        "Origin": f"http://127.0.0.1:{server.server_port}", "X-Data-Dog": "launcher",
                    })
                    assert conn.getresponse().status == expected
                finally:
                    conn.close()
            assert requests == [("trial", 1)]
        finally:
            server.shutdown()
            helper.join()

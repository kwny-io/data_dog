"""No sockets, subprocesses, service or real database access."""
import importlib.util
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def launcher(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "admin_launcher", Path(__file__).resolve().parents[1] / "tools/launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = tmp_path
    module.LOGS = tmp_path / "logs"
    module.probe = Mock(return_value="off")
    module.spawn = Mock(side_effect=AssertionError("unexpected process"))
    monkeypatch.setattr(module.shutil, "which", lambda name: "node")
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    return module


def test_environment_never_starts_services(launcher, tmp_path):
    services = {k: launcher.Service(k) for k in launcher.PORTS}
    assert not launcher.environment(services)["ok"]
    python = tmp_path / ".venv" / ("Scripts/python.exe" if launcher.os.name == "nt" else "bin/python")
    next_cli = tmp_path / "web/node_modules/next/dist/bin/next"
    for item in (python, next_cli):
        item.parent.mkdir(parents=True)
        item.touch(mode=0o700)
    (tmp_path / "data_dog.db").touch()
    assert not launcher.environment(services)["ok"]
    with sqlite3.connect(tmp_path / "data_dog.db") as connection:
        connection.execute("CREATE TABLE alerts (id integer)")
        connection.execute("CREATE TABLE candidates (id integer)")
    connection.close()
    assert launcher.environment(services)["ok"]
    launcher.probe.return_value = "busy"
    report = launcher.environment(services)
    assert not report["ok"] and str(tmp_path) not in str(report)
    launcher.spawn.assert_not_called()
    assert {call.args[0] for call in launcher.probe.call_args_list} == {"api", "web"}


@pytest.mark.parametrize(("api", "final", "calls"), [
    (["starting", "ready"], "passed", ["api+", "api", "web+", "web"]),
    (["starting", "failed"], "failed", ["api+", "api"]),
    (["busy"], "failed", ["api+"]),
])
def test_sequential_launch(launcher, api, final, calls):
    actions = []

    def service(key, states):
        def check(start=False):
            actions.append(key + ("+" if start else ""))
            return {"state": states.pop(0)}
        return SimpleNamespace(check=check)

    launcher.environment = Mock(return_value={"ok": True, "checks": []})
    task = launcher.WorkspaceStartup({"api": service("api", api),
                                      "web": service("web", ["starting", "ready"])})
    task._work()
    assert task.status()["state"] == final
    assert actions == calls


def test_blocked_preflight_or_existing_service_never_respawns(launcher):
    task = launcher.WorkspaceStartup({k: launcher.Service(k) for k in launcher.PORTS})
    task._work()
    assert task.status()["state"] == "failed"
    launcher.probe.return_value = "ready"
    task._work()
    assert task.status()["state"] == "passed"
    launcher.spawn.assert_not_called()


def test_launcher_requires_local_post_and_rejects_double_click(launcher, monkeypatch):
    task = launcher.WorkspaceStartup({})
    worker = Mock()
    monkeypatch.setattr(launcher.threading, "Thread", worker)
    handler = object.__new__(launcher.Handler)
    handler.server = SimpleNamespace(server_port=8790, workspace=task, services={})
    handler.headers = {"Host": "127.0.0.1:8790", "X-Data-Dog": "launcher"}
    handler.reply = Mock(side_effect=lambda status, *args: status)
    handler.path = "/workspace/start"
    assert handler.handle_request(False) == 404
    assert handler.handle_request(True) == 403
    handler.headers["Origin"] = "http://127.0.0.1:8790"
    assert handler.handle_request(True) == 202
    assert handler.handle_request(True) == 409
    worker.return_value.start.assert_called_once()
    handler.path = "/start/all"
    assert handler.handle_request(True) == 404


def test_web_probe_only_checks_fixed_local_login_after_redirect(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "launcher_probe", Path(__file__).resolve().parents[1] / "tools/launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "available", lambda port: False)
    module.fetch = Mock(side_effect=[(307, b""), (200, "/_next/ 遥测故障调查台".encode())])
    module.web_scripts_ready = Mock(return_value=True)
    assert module.probe("web") == "ready"
    assert [call.args for call in module.fetch.call_args_list] == [(3000, "/"), (3000, "/login")]
    module.web_scripts_ready.assert_called_once_with(3000, "/_next/ 遥测故障调查台".encode())

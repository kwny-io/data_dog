"""Local launcher contracts, without starting Next, MuJoCo or a real database."""

import importlib.util
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def launcher():
    path = Path(__file__).resolve().parents[1] / "tools" / "launcher.py"
    spec = importlib.util.spec_from_file_location("local_launcher", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("key", ["web", "api", "sim"])
def test_independent_start_and_double_click(launcher, key):
    launcher.probe = Mock(return_value="off")
    child = Mock()
    child.poll.return_value = None
    launcher.spawn = Mock(return_value=child)
    with launcher.Launcher(0) as server:
        assert all(s.check()["state"] == "off" for s in server.services.values())
        launcher.spawn.assert_not_called()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(server.services[key].check, [True, True]))
        assert all(r["state"] == "starting" for r in results)
        launcher.spawn.assert_called_once_with(key)
        launcher.probe.return_value = "ready"
        assert server.services[key].check(start=True)["state"] == "ready"
        launcher.spawn.assert_called_once_with(key)


def test_port_conflict_and_start_failure(launcher):
    service = launcher.Service("api")
    launcher.probe = Mock(return_value="busy")
    launcher.spawn = Mock(side_effect=OSError("missing dependency"))
    assert service.check(start=True)["state"] == "busy"
    launcher.spawn.assert_not_called()
    launcher.probe.return_value = "off"
    assert service.check(start=True)["state"] == "failed"
    assert service.check()["detail"] == "missing dependency"
    launcher.spawn.assert_called_once_with("api")


def test_only_local_page_can_start_known_service(launcher):
    launcher.probe = Mock(return_value="off")
    launcher.spawn = Mock()
    with launcher.Launcher(0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host = f"127.0.0.1:{server.server_port}"
        page = {"Origin": "http://" + host, "X-Data-Dog": "launcher"}

        def send(method, path, headers):
            conn = HTTPConnection(host, timeout=4)
            try:
                conn.request(method, path, headers=headers)
                return conn.getresponse().status
            finally:
                conn.close()

        try:
            assert send("GET", "/", {}) == 200
            assert send("GET", "/status/sim", {}) == 200
            assert send("GET", "/start/sim", {}) == 404
            assert send("POST", "/start/sim", {}) == 403
            assert send("POST", "/start/sim", {**page, "Origin": "http://other"}) == 403
            assert send("POST", "/start/sim", {**page, "Host": "other"}) == 403
            assert send("POST", "/start/all", page) == 404
            launcher.spawn.assert_not_called()
            assert send("POST", "/start/sim", page) == 200
            launcher.spawn.assert_called_once_with("sim")
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("key", ["web", "api", "sim"])
def test_command_and_local_defaults(launcher, key, tmp_path, monkeypatch):
    launcher.ROOT = tmp_path
    launcher.LOGS = tmp_path / "logs"
    next_cli = tmp_path / "web/node_modules/next/dist/bin/next"
    next_cli.parent.mkdir(parents=True)
    next_cli.touch()
    popen = Mock()
    monkeypatch.setattr(launcher.shutil, "which", lambda _: "node")
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    launcher.spawn(key)
    popen.assert_called_once()
    args = popen.call_args.args[0]
    env = popen.call_args.kwargs["env"]
    if key == "api":
        assert args[1:] == ["-m", "data_dog.service"]
        assert env["DD_SERVICE_HOST"] == launcher.HOST
        assert env["DD_SERVICE_PORT"] == "8000"
        assert env["DD_INVESTIGATE_OFFLINE"] == "1"
        assert env["DD_AUTO_MIGRATE"] == "0"
    elif key == "sim":
        assert args[1:7] == [
            "-m",
            "data_dog.go2_sim.server",
            "--host",
            launcher.HOST,
            "--port",
            "8099",
        ]
    else:
        assert args == ["node", str(next_cli), "dev", "-H", launcher.HOST, "-p", "3000"]
        assert env["DD_WEB_API_BASE_URL"] == "http://127.0.0.1:8000"
        assert env["DD_WEB_TENANT"] == "tenant-demo"

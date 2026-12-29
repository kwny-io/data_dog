"""Local launcher contracts, without starting Next, MuJoCo or a real database."""

import importlib.util
import json
import os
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


def test_web_start_uses_fresh_isolated_production_build(launcher, tmp_path, monkeypatch):
    launcher.ROOT = tmp_path
    launcher.LOGS = tmp_path / "logs"
    web = tmp_path / "web"
    dist = web / ".next-launch"
    source = web / "app/page.tsx"
    for file in (web / "node_modules/next/dist/bin/next", source, dist / "server/app/page.js",
                 dist / "routes-manifest.json", dist / "static/chunks/main-app-abcd.js"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("ok")
    marker = dist / "BUILD_ID"
    marker.write_text("production")
    required = dist / "required-server-files.json"
    required.write_text(json.dumps({"config": {"distDir": ".next-launch"}}))
    monkeypatch.setenv("NEXT_DIST_DIR", ".next-launch")
    monkeypatch.setattr(launcher.shutil, "which", lambda _: "node")
    popen = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    launcher.spawn("web")
    assert popen.call_args.args[0][2:] == ["start", "-H", "127.0.0.1", "-p", "3000"]
    assert popen.call_args.kwargs["env"]["NEXT_DIST_DIR"] == ".next-launch"
    assert not (web / ".next").exists()
    required.write_text('{"config":{"distDir":".next-launch","output":"standalone"}}')
    assert not launcher.production_web_ready(web)
    required.write_text("truncated")
    assert not launcher.production_web_ready(web)
    required.write_text(json.dumps({"config": {"distDir": ".next-launch"}}))
    os.utime(source, (marker.stat().st_mtime + 10,) * 2)
    launcher.spawn("web")
    assert popen.call_args.args[0][2] == "dev"
    assert "NEXT_DIST_DIR" not in popen.call_args.kwargs["env"]


@pytest.mark.parametrize(("status", "mime", "expected"), [
    (200, "application/javascript", "ready"), (200, "text/javascript", "ready"),
    (404, "text/html", "assets"), (200, "text/html", "assets"),
    (302, "application/javascript", "assets"),
])
def test_web_probe_checks_local_scripts_only(launcher, status, mime, expected):
    launcher.available = Mock(return_value=False)
    shell = (
        '遥测故障调查台<script src="https://elsewhere.example/app.js"></script>'
        '<script src="/_next/static/chunks/../other.js"></script>'
        '<script async src="/_next/static/chunks/main-app-abc123.js?v=1"></script>'
    ).encode()
    launcher.fetch = Mock(return_value=(200, shell))
    launcher.HTTPConnection = Mock()
    conn = launcher.HTTPConnection.return_value
    response = conn.getresponse.return_value
    response.status = status
    response.headers.get_content_type.return_value = mime
    assert launcher.probe("web") == expected
    launcher.HTTPConnection.assert_called_once_with("127.0.0.1", 3000, timeout=1.5)
    conn.request.assert_called_once_with("HEAD", "/_next/static/chunks/main-app-abc123.js")
    conn.close.assert_called_once()
    assert not launcher.web_scripts_ready(3000, b"<script src='/_next/static/chunks/webpack.js'></script>")


@pytest.mark.parametrize(("running", "faults_ok", "error", "expected"), [
    (False, True, None, "stopped"),
    (True, False, None, "catalog"),
    (True, True, "MemoryError: private details", "memory"),
    (True, True, "RuntimeError: private details", "render"),
    (True, True, None, "ready"),
])
def test_sim_health_includes_controls_and_renderer(launcher, running, faults_ok, error, expected):
    state = {"running": running, "paused": True, "data_plane": {}, "postures": ["stand"],
             "frame": {"error": error, "hz": 0 if error else 2, "bytes": 1234}}
    catalog = (200, b'{"faults":[{}],"postures":[{}]}') if faults_ok else (503, b"unavailable")
    launcher.available = Mock(return_value=False)
    launcher.fetch = Mock(side_effect=[(200, json.dumps(state).encode()), catalog])
    launcher.spawn = Mock()
    service = launcher.Service("sim")
    service.child = Mock()
    service.child.poll.return_value = None
    result = service.check(start=True)
    assert result["state"] == expected
    assert "private" not in str(result)
    launcher.spawn.assert_not_called()

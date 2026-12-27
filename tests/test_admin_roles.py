"""Local activation must be explicit and role checks must cover business writes."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

from data_dog.service.admin_access import allowed


@pytest.mark.parametrize(("method", "path", "roles"), [
    ("GET", "/v1/admin/operations", {"admin", "device"}),
    ("GET", "/v1/admin/reports", {"admin", "viewer", "dispatcher", "technician", "reviewer"}),
    ("GET", "/v1/admin/unknown", set()),
    ("GET", "/v1/audit", {"admin"}),
    ("POST", "/v1/admin/data/backups", {"admin"}),
    ("POST", "/v1/fleet/devices", {"admin", "device"}),
    ("POST", "/v1/fleet/warnings/w/ack", {"admin", "dispatcher"}),
    ("PUT", "/v1/oncall", {"admin", "dispatcher"}),
    ("POST", "/v1/feedback", {"admin", "technician"}),
    ("POST", "/v1/fleet/devices/A/labels", {"admin", "reviewer"}),
])
def test_role_boundaries(method, path, roles):
    all_roles = ("admin", "device", "dispatcher", "technician", "reviewer", "viewer", "other")
    assert {r for r in all_roles if allowed(r, method, path)} == roles


def test_launcher_picks_up_bootstrap_on_next_start(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "tools" / "launcher.py"
    spec = importlib.util.spec_from_file_location("local_bootstrap", path)
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    launcher.ROOT, launcher.LOGS = tmp_path, tmp_path / "logs"
    popen = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "node")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("DD_ADMIN_DIR", raising=False)
    monkeypatch.delenv("DD_ADMIN_TENANT", raising=False)
    launcher.spawn("api")
    assert "DD_ADMIN_DIR" not in popen.call_args.kwargs["env"]
    site = tmp_path / "DataDog" / "tenant-demo"
    site.mkdir(parents=True)
    launcher.spawn("api")
    env = popen.call_args.kwargs["env"]
    assert env["DD_ADMIN_DIR"] == str(site) and env["DD_ADMIN_TENANT"] == "tenant-demo"
    monkeypatch.setenv("DD_ADMIN_TENANT", "separate")
    launcher.spawn("api")
    assert "DD_ADMIN_DIR" not in popen.call_args.kwargs["env"]
    cli = tmp_path / "web/node_modules/next/dist/bin/next"
    cli.parent.mkdir(parents=True)
    cli.touch()
    launcher.spawn("web")
    assert popen.call_args.kwargs["env"]["DD_WEB_TENANT"] == "separate"

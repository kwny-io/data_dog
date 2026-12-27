"""Isolated local settings and API contracts."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from data_dog import settings
from data_dog.service import admin_settings as config
from data_dog.service.routes import admin_settings as routes

URL = "/v1/admin/settings"


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "admin"
    monkeypatch.setenv("DD_ADMIN_DIR", str(root))
    monkeypatch.setenv("DD_ADMIN_TENANT", "site")
    for key in (
        "DD_LLM_MODEL",
        "DATA_DOG_MODEL",
        "DD_INVESTIGATE_TIMEOUT_S",
        "DD_INVESTIGATE_MAX_STEPS",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.setattr(config, "_applied", {})
    audits = []
    monkeypatch.setattr(routes.audit, "record", lambda **kwargs: audits.append(kwargs))
    user = {"username": "alice", "role": "admin", "tenant": "site"}
    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.admin = user
        return await call_next(request)

    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client, user, root, audits


def draft(**changes):
    return {**config.DEFAULTS.model_dump(), **changes}


def test_two_writers_cannot_both_replace_the_same_version(site):
    client, _, root, _ = site
    ready = Barrier(2, timeout=5)

    def write(refresh):
        ready.wait()
        return client.put(URL, json=draft(refresh_seconds=refresh))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(write, [20, 25]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    saved = next(r.json() for r in responses if r.is_success)
    assert saved["version"] == 1
    assert json.loads((root / "settings.json").read_text()) == {**saved["values"], "version": 1}


def test_read_and_startup_do_not_create_missing_settings(site):
    client, _, root, _ = site
    before = dict(os.environ)
    config.apply_saved_settings()
    assert dict(os.environ) == before
    info = client.get(URL).json()
    assert info["version"] == 0 and info["values"] == info["defaults"]
    assert info["pending_restart"] == [] and config.get_refresh_seconds() == 15
    assert not root.exists()


def test_save_conflict_apply_and_restore(site):
    client, _, root, audits = site
    data = draft(
        refresh_seconds=5, model="trial-model", investigate_timeout_s=100, investigate_max_steps=1
    )
    saved = client.put(URL, json=data).json()
    assert saved["version"] == 1 and config.get_refresh_seconds() == 5
    assert set(saved["pending_restart"]) == {
        "model",
        "investigate_timeout_s",
        "investigate_max_steps",
    }
    assert not settings.llm_model() and settings.investigate_max_steps() == 8
    assert audits[-1]["actor"] == "alice" and audits[-1]["tenant_id"] == "site"
    assert "trial-model" not in json.dumps(audits)
    assert client.put(URL, json=draft()).status_code == 409
    assert audits[-1]["outcome"] == "denied"
    assert json.loads((root / "settings.json").read_text()) == {**data, "version": 1}
    config.apply_saved_settings()
    assert settings.llm_model() == "trial-model" and settings.investigate_timeout_s() == 100
    assert settings.investigate_max_steps() == 1
    assert not client.get(URL).json()["pending_restart"]
    restored = client.put(URL, json={**saved["defaults"], "version": 1}).json()
    assert restored["version"] == 2
    config.apply_saved_settings()
    assert settings.llm_model() == "" and settings.investigate_max_steps() == 8


@pytest.mark.parametrize("model_key", ["DD_LLM_MODEL", "DATA_DOG_MODEL"])
def test_deployment_overrides_are_preserved_and_private(site, monkeypatch, model_key):
    client, _, _, _ = site
    monkeypatch.setenv(model_key, "private-model")
    monkeypatch.setenv("DD_INVESTIGATE_TIMEOUT_S", "42.5")
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    assert client.put(URL, json=draft(model="trial", investigate_timeout_s=30)).is_success
    config.apply_saved_settings()
    assert settings.llm_model() == "private-model"
    response = client.get(URL)
    assert "private-model" not in response.text
    info = response.json()
    assert info["effective"]["investigate_timeout_s"] == 42.5
    assert info["service"]["offline"]
    assert set(info["overridden"]) == {"model", "investigate_timeout_s"}
    assert not info["pending_restart"]


def test_site_and_admin_required(site, monkeypatch):
    client, user, root, _ = site
    for role in ("device", "dispatcher", "technician", "reviewer", "viewer"):
        user["role"] = role
        assert client.get(URL).status_code == client.put(URL, json=draft()).status_code == 403
    user.update(role="admin", tenant="other")
    assert client.put(URL, json=draft()).status_code == 403
    user.clear()
    assert client.get(URL).status_code == 403
    monkeypatch.delenv("DD_ADMIN_TENANT")
    assert client.get(URL).status_code == 404
    monkeypatch.setenv("DD_ADMIN_TENANT", "site")
    monkeypatch.setenv("DD_ADMIN_DIR", "relative")
    assert client.get(URL).status_code == 404
    assert not root.exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"refresh_seconds": 4},
        {"refresh_seconds": 121},
        {"refresh_seconds": "15"},
        {"investigate_timeout_s": 101},
        {"investigate_max_steps": True},
        {"investigate_max_steps": 17},
        {"model": "sk-private"},
        {"model": "../private"},
        {"actor": "private"},
        {"DD_LLM_API_KEY": "private"},
        {"investigate_offline": False},
        {"version": -1},
    ],
)
def test_strict_safe_fields_no_input_echo(site, changes):
    client, _, root, audits = site
    response = client.put(URL, json=draft(**changes))
    assert response.status_code == 422 and "private" not in response.text
    assert audits[-1]["outcome"] == "denied" and "private" not in json.dumps(audits)
    assert not root.exists()


def test_replace_failure_leaves_valid_copy_and_damaged_file_fails_closed(site, monkeypatch):
    client, _, root, audits = site
    assert client.put(URL, json=draft(refresh_seconds=120)).is_success

    def failed(*_):
        raise OSError("private")

    monkeypatch.setattr(config.os, "replace", failed)
    response = client.put(URL, json=draft(version=1))
    assert response.status_code == 503 and "private" not in response.text
    assert audits[-1]["outcome"] == "error"
    assert config.get_refresh_seconds() == 120
    assert not list(root.glob(".settings-*"))
    path = root / "settings.json"
    path.write_text("private")
    assert client.get(URL).status_code == 503 and "private" not in client.get(URL).text
    assert client.put(URL, json=draft()).status_code == 503
    assert path.read_text() == "private"
    config.apply_saved_settings()
    assert config.get_refresh_seconds() == 15

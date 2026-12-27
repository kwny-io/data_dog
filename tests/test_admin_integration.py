"""Run the registered application through its outer API key and account guards."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from data_dog.service import admin_users
from data_dog.service.app import create_app
from data_dog.service.fleet import Profile, register
from data_dog.storage.db import init_db, session_scope

SITE = "local-site"
PASSWORD = "Local-Simulation-Only-2026"
BASE = "/v1/admin/"
SESSION = "X-DD-Admin-Session"


@pytest.fixture()
def installation(tmp_path, monkeypatch):
    for name in ("DD_ORDER_ACCESS", "DD_ORDER_PROXY_TOKEN", "DD_TENANT_KEYS"):
        monkeypatch.delenv(name, raising=False)
    url = f"sqlite:///{(tmp_path / 'demo.db').as_posix()}"
    for k, v in {
        "DD_DATABASE_URL": url, "DD_API_KEY": "isolated-key", "DD_ADMIN_DIR": str(tmp_path / "site"),
        "DD_ADMIN_TENANT": SITE, "DD_NOTIFY_ENABLED": "0", "DD_INVESTIGATE_OFFLINE": "1",
        "DD_AUTO_MIGRATE": "0", "DD_STREAM_ENABLED": "0",
    }.items():
        monkeypatch.setenv(k, v)
    init_db(url)
    with session_scope(tenant_id=SITE) as s:
        register(s, SITE, Profile(serial="A", source="simulation", channel="file"))
    admin_users.create_initial_admin(SITE, "chief", PASSWORD)
    # Avoid starting any service background job.
    client = TestClient(create_app(), headers={"X-API-Key": "isolated-key", "X-Tenant-Id": SITE})
    yield client
    client.close()


def sign_in(client, username="chief"):
    res = client.post(BASE + "login", json={"username": username, "password": PASSWORD})
    assert res.status_code == 200, res.text
    token = res.headers["x-dd-session-token"]
    assert token not in res.text and PASSWORD not in res.text
    return {SESSION: token}


def test_role_matrix_and_immediate_session_revocation(installation):
    client = installation
    assert client.get(BASE + "session").json()["authenticated"] is False
    assert client.get(BASE + "users", headers={"X-DD-Order-User": "chief"}).status_code == 401
    root = sign_in(client)
    assert client.get(BASE + "users", headers={**root, "X-Tenant-Id": "wrong"}).status_code == 403
    assert client.get(BASE + "users", headers={**root, "X-API-Key": "invalid"}).status_code == 401
    sessions = {}
    for role in ("device", "dispatcher", "technician", "reviewer", "viewer"):
        res = client.post(BASE + "users", headers=root, json={
            "username": role, "role": role, "password": PASSWORD,
        })
        assert res.status_code == 200, res.text
        auth = sessions[role] = sign_in(client, role)
        info = client.get(BASE + "session", headers=auth).json()
        assert info["pages"] == (["operations"] if role == "device" else ["reports"])
        for page in ("users", "audit", "settings", "versions", "data"):
            assert client.get(BASE + page, headers=auth).status_code == 403
        assert client.get("/v1/audit", headers=auth).status_code == 403
        assert client.post(BASE + "data/backups", headers=auth).status_code == 403

    headers = sessions["viewer"]
    for path in ("/v1/fleet/devices", "/v1/fleet/orders", "/v1/feedback", "/v1/investigations"):
        assert client.post(path, json={}, headers=headers).status_code == 403
    assert client.get(BASE + "reports", headers=headers).status_code == 200
    assert client.get(BASE + "operations", headers=sessions["device"]).status_code == 200
    assert client.put(BASE + "users/viewer", json={"enabled": False}, headers=root).status_code == 200
    assert client.get(BASE + "reports", headers=headers).status_code == 401
    res = client.get(BASE + "audit", headers=root, params={"action": "admin.account.create"})
    assert res.status_code == 200 and "chief" in res.text
    assert PASSWORD not in res.text and root[SESSION] not in res.text
    assert client.post(BASE + "logout", headers=root).status_code == 200
    assert client.get(BASE + "users", headers=root).status_code == 401


def test_real_settings_backup_and_report(installation):
    client = installation
    root = sign_in(client)
    for page in ("operations", "reports", "versions", "audit", "data", "settings", "users"):
        res = client.get(BASE + page, headers=root)
        assert res.status_code == 200, (page, res.text)
        assert PASSWORD not in res.text and root[SESSION] not in res.text
    data = client.get(BASE + "settings", headers=root).json()
    update = {**data["values"], "version": data["version"], "refresh_seconds": 24}
    assert client.put(BASE + "settings", headers=root, json=update).status_code == 200
    assert client.put(BASE + "settings", headers=root, json=update).status_code == 409
    assert client.get(BASE + "session", headers=root).json()["refresh_seconds"] == 24
    backup = BASE + "data/backups"
    res = client.post(backup, headers=root)
    assert res.status_code == 200, res.text
    for step in ("verify", "drill"):
        verified = client.post(backup + "/" + res.json()["id"] + "/" + step, headers=root)
        assert verified.status_code == 200 and verified.json()["verified"]
        assert verified.json()["counts"] == res.json()["counts"]
    for period in ("day", "week", "month"):
        report = client.get(BASE + "reports", headers=root, params={"period": period})
        assert report.status_code == 200 and json.loads(report.content)


def test_site_accounts_keep_order_review_separate(installation):
    client = installation
    auth = {}
    for name, role in (("desk", "dispatcher"), ("alice", "technician"), ("ben", "reviewer")):
        admin_users.create_user(SITE, "chief", name, role, PASSWORD)
        auth[name] = sign_in(client, name)
    order = {"device_id": "fleet.simulation.A", "component": "motor",
             "title": "check", "owner": "alice"}
    path = "/v1/fleet/orders"
    assert client.post(path, json=order, headers=auth["alice"]).status_code == 403
    ticket = client.post(path, json=order, headers=auth["desk"]).json()["order"]
    path += "/" + ticket["id"]
    repair = {"action": "repair", "revision": ticket["revision"], "note": "done"}
    ticket = client.post(path, json=repair, headers=auth["alice"]).json()["order"]
    approve = {"action": "pass", "revision": ticket["revision"], "note": "verified"}
    assert client.post(path, json=approve, headers=auth["alice"]).status_code == 403
    ticket = client.post(path, json=approve, headers=auth["ben"]).json()["order"]
    assert ticket["state"] == "closed"
    assert [item["actor"] for item in ticket["history"]] == ["desk", "alice", "ben"]


def test_opt_in_fails_closed_on_partial_configuration(installation, monkeypatch):
    client = installation
    monkeypatch.delenv("DD_ADMIN_DIR")
    assert client.get(BASE + "session").status_code == 503
    assert client.get("/v1/fleet/devices").status_code == 503
    monkeypatch.delenv("DD_ADMIN_TENANT")
    assert client.get(BASE + "session").json()["enabled"] is False
    assert client.get(BASE + "users").status_code == 403
    assert client.get("/v1/fleet/devices").status_code == 200

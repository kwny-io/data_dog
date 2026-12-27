"""Isolated account store and in-process HTTP tests. No telemetry database required."""

import hashlib
import re
import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from data_dog.service import admin_users as accounts
from data_dog.service.routes.admin_users import router

TENANT = "test-site"
PASSWORD = "only-for-test-example"
TOKEN = "X-DD-Session-Token"
SESSION = "X-DD-Admin-Session"
USERS = "/v1/admin/users"
LOGIN = "/v1/admin/login"
LOGOUT = "/v1/admin/logout"


@pytest.fixture
def site(tmp_path, monkeypatch):
    directory = tmp_path / "site"
    monkeypatch.setenv("DD_ADMIN_DIR", str(directory))
    monkeypatch.setenv("DD_ADMIN_TENANT", TENANT)
    return directory


@pytest.fixture
def http(site, monkeypatch):
    # Only the storage test below uses the production KDF cost.
    monkeypatch.setattr(accounts, "_ITERATIONS", 1000)
    accounts.create_initial_admin(TENANT, "Root", PASSWORD)
    app = FastAPI()

    @app.middleware("http")
    async def session(request: Request, call_next):
        request.state.admin = accounts.authenticate_session(
            TENANT, request.headers.get(SESSION, "")
        )
        return await call_next(request)

    app.include_router(router)
    with TestClient(app) as client:
        yield client


def sign_in(http, username="Root", password=PASSWORD):
    response = http.post(LOGIN, json={"username": username, "password": password})
    assert response.status_code == 200
    assert set(response.json()) == {"username", "role"}
    assert response.headers["Cache-Control"] == "no-store"
    return {SESSION: response.headers[TOKEN]}


def add(http, headers, name, role="viewer"):
    return http.post(
        USERS, headers=headers, json={"username": name, "role": role, "password": PASSWORD}
    )


def test_initialization_and_persistence_use_salted_kdf_digest_only(site, monkeypatch):
    accounts.create_initial_admin(TENANT, "root", PASSWORD)
    with pytest.raises(accounts.AccountError, match="already_initialized"):
        accounts.create_initial_admin(TENANT, "replacement", PASSWORD)
    accounts.create_user(TENANT, "root", "member", "technician", PASSWORD)
    identity, token = accounts.login(TENANT, "ROOT", PASSWORD)
    assert identity == {"username": "root", "role": "admin"}
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    path = site / "admin-users.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        users = db.execute("SELECT salt,password_hash,iterations FROM users").fetchall()
        assert users[0][0] != users[1][0] and users[0][1] != users[1][1]
        salt, digest, cost = users[0]
        assert len(salt) >= 16 and cost >= 600_000
        assert hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), salt, cost) == digest
        assert (
            db.execute("SELECT digest FROM sessions").fetchone()[0]
            == hashlib.sha256(token.encode()).digest()
        )
    assert all(raw not in path.read_bytes() for raw in (token.encode(), PASSWORD.encode()))
    assert accounts.authenticate_session(TENANT, token) == {**identity, "tenant": TENANT}
    assert accounts.authenticate_session("wrong", token) is None
    assert accounts.list_members("wrong") == {}
    monkeypatch.setenv("DD_ADMIN_TENANT", "wrong")
    assert accounts.authenticate_session("wrong", token) is None
    assert accounts.list_members("wrong") == {}
    with pytest.raises(accounts.AccountError, match="site_unavailable"):
        accounts.create_initial_admin("wrong", "other", PASSWORD)


def test_unconfigured_or_uninitialized_is_closed(site, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    credentials = {"username": "admin", "password": PASSWORD}
    with TestClient(app) as client:
        for directory, tenant in (
            (str(site), TENANT),
            ("", TENANT),
            ("relative", TENANT),
            (str(site), ""),
        ):
            monkeypatch.setenv("DD_ADMIN_DIR", directory)
            monkeypatch.setenv("DD_ADMIN_TENANT", tenant)
            response = client.post(LOGIN, json=credentials)
            assert response.status_code == 503
            assert not site.exists() and str(site) not in response.text
            assert TOKEN not in response.headers
            assert accounts.list_members(TENANT) == {}
            assert accounts.authenticate_session(TENANT, "a" * 43) is None


def test_roles_user_list_and_authority_come_from_session(http):
    assert http.get(USERS, headers={"X-DD-User": "Root"}).status_code == 401
    root = sign_in(http)
    for role in accounts.ROLES:
        name = f"member-{role}"
        assert add(http, root, name, role).status_code == 200
        member = sign_in(http, name)
        assert http.get(USERS, headers=member).status_code == (200 if role == "admin" else 403)
        if role != "admin":
            assert add(http, member, "forged-admin", "admin").status_code == 403
            assert (
                http.put(USERS + "/Root", headers=member, json={"enabled": False}).status_code
                == 403
            )
    assert add(http, root, "ROOT").status_code == 409
    assert accounts.list_members(TENANT) == {
        "Root": "admin",
        **{f"member-{r}": r for r in accounts.ROLES},
    }
    response = http.get(USERS, headers=root)
    assert response.json()["actor"] == "Root"
    assert len(response.json()["users"]) == 7
    assert all(
        not {"salt", "password", "password_hash", "digest", "token"} & row.keys()
        for row in response.json()["users"]
    )
    assert all(item not in response.text for item in (root[SESSION], PASSWORD))
    assert any(
        row["action"] == "create" and row["actor"] == "Root" for row in response.json()["audit"]
    )


@pytest.mark.parametrize(
    "change", [{"role": "viewer"}, {"enabled": False}, {"role": "device", "enabled": False}]
)
def test_last_admin_change_rolls_back(http, change):
    root = sign_in(http)
    assert add(http, root, "second", "admin").status_code == 200
    assert http.put(USERS + "/second", headers=root, json={"enabled": False}).status_code == 200
    result = http.put(USERS + "/Root", headers=root, json=change)
    assert result.status_code == 409 and result.json()["reason"] == "last_admin"
    assert accounts.list_members(TENANT) == {"Root": "admin"}
    assert http.get(USERS, headers=root).status_code == 200


def test_session_lifecycle_across_role_disable_reset_and_revoke(http):
    root = sign_in(http)
    assert add(http, root, "operator").status_code == 200
    first, second = sign_in(http, "operator"), sign_in(http, "operator")
    assert first != second
    path = USERS + "/operator"
    assert http.put(path, headers=root, json={"role": "reviewer", "revision": 1}).status_code == 200
    for session in (first, second):
        assert accounts.authenticate_session(TENANT, session[SESSION]) is None
    assert accounts.list_members(TENANT)["operator"] == "reviewer"
    fresh = sign_in(http, "operator")
    assert http.put(path, headers=root, json={"enabled": False, "revision": 1}).status_code == 409
    assert accounts.authenticate_session(TENANT, fresh[SESSION])["role"] == "reviewer"
    assert http.put(path, headers=root, json={"enabled": False}).status_code == 200
    assert "operator" not in accounts.list_members(TENANT)
    assert http.post(LOGIN, json={"username": "operator", "password": PASSWORD}).status_code == 401
    assert http.put(path, headers=root, json={"enabled": True}).status_code == 200
    assert accounts.authenticate_session(TENANT, fresh[SESSION]) is None
    old = sign_in(http, "operator")
    new_password = "another-synthetic-test"
    assert (
        http.post(path + "/password", headers=root, json={"password": new_password}).status_code
        == 200
    )
    assert accounts.authenticate_session(TENANT, old[SESSION]) is None
    assert http.post(LOGIN, json={"username": "operator", "password": PASSWORD}).status_code == 401
    current = sign_in(http, "operator", new_password)
    assert http.post(path + "/revoke", headers=root, json={}).status_code == 200
    assert accounts.authenticate_session(TENANT, current[SESSION]) is None
    response = http.get(USERS, headers=root)
    assert new_password not in response.text
    assert {row["action"] for row in response.json()["audit"]} >= {
        "initialize",
        "create",
        "login",
        "login_failed",
        "disable",
        "enable",
        "role",
        "reset_password",
        "revoke",
    }


def test_logout_only_this_session_and_expiry_boundary(http, monkeypatch):
    now = 10000
    monkeypatch.setattr(accounts, "time", SimpleNamespace(time=lambda: now))
    first, second = sign_in(http), sign_in(http)
    assert (
        http.post(
            LOGOUT, headers=[(SESSION, first[SESSION]), (SESSION, second[SESSION])]
        ).status_code
        == 401
    )
    assert http.post(LOGOUT, headers=first).status_code == 200
    assert http.get(USERS, headers=first).status_code == 401
    assert http.get(USERS, headers=second).json()["users"][0]["active_sessions"] == 1
    now += accounts.SESSION_SECONDS
    assert http.get(USERS, headers=second).status_code == 401
    assert accounts.authenticate_session(TENANT, "not-a-token") is None


def test_persistent_login_throttle_without_account_disclosure(http, monkeypatch):
    now = 10000
    monkeypatch.setattr(accounts, "time", SimpleNamespace(time=lambda: now))

    def login(name, password):
        return http.post(LOGIN, json={"username": name, "password": password})

    unknown = login("nobody", "incorrect")
    for username in ("Root", "root", "ROOT", "Root", "ROOT"):
        result = login(username, "incorrect")
        assert result.status_code == 401 and result.json() == unknown.json()
        assert TOKEN not in result.headers
    blocked = login("Root", PASSWORD)
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) == 300
    now += 300
    assert login("Root", PASSWORD).status_code == 200


def test_bad_inputs_never_echo_password_or_accept_actor(http):
    root = sign_in(http)
    for payload in (
        {"role": "owner"},
        {"username": "a..b"},
        {"username": "two words"},
        {"password": 123},
        {"actor": "Root"},
        {"tenant": TENANT},
        {"password": "short"},
    ):
        data = {"username": "new", "password": PASSWORD, "role": "viewer", **payload}
        response = http.post(USERS, headers=root, json=data)
        assert response.status_code == 422 and PASSWORD not in response.text
    for payload in (
        [PASSWORD],
        {"password": PASSWORD},
        {"username": "Root", "password": [PASSWORD]},
    ):
        rejected = http.post(LOGIN, json=payload)
        assert rejected.status_code == 422 and PASSWORD not in rejected.text
    for change in (
        {"enabled": "false"},
        {"enabled": 0},
        {"role": "unknown"},
        {"revision": True},
        {"actor": "Root"},
    ):
        assert http.put(USERS + "/Root", headers=root, json=change).status_code == 422
    assert accounts.list_members(TENANT) == {"Root": "admin"}


def test_cli_confirms_password_and_never_reinitializes(site, monkeypatch, capsys):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "setup_admin.py"))
    answers = iter([PASSWORD, "mismatch", PASSWORD, PASSWORD, PASSWORD, PASSWORD])
    monkeypatch.setattr(cli["getpass"], "getpass", lambda _: next(answers))
    assert cli["main"](["--username", "root"]) == 1
    assert not site.exists()
    assert cli["main"](["--username", "root"]) == 0
    assert cli["main"](["--username", "other"]) == 1
    assert accounts.list_members(TENANT) == {"root": "admin"}
    output = capsys.readouterr()
    assert PASSWORD not in output.err + output.out

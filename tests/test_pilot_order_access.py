"""Exercise the actual work-order HTTP routes with an isolated simulation device."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service.fleet import Profile, register
from data_dog.service.routes.fleet import router
from data_dog.storage.db import init_db, reset_engine, session_scope

ORDERS = "/v1/fleet/orders"
TICKET = {"device_id": "fleet.simulation.A", "component": "motor", "title": "inspect"}
TOKEN = "test-only-order-token-" + "a" * 20
POLICY = json.dumps({
    "alpha": {"alice": ["dispatcher"], "bob": ["technician", "reviewer"],
              "cara": ["reviewer"], "dan": ["technician"]},
    "beta": {"alice": ["reviewer"], "ed": ["dispatcher"]},
})


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "pilot-order.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_ORDER_ACCESS", POLICY)
    monkeypatch.setenv("DD_ORDER_PROXY_TOKEN", TOKEN)
    reset_engine()
    try:
        init_db(url)
        with session_scope(tenant_id="alpha") as session:
            register(session, "alpha", Profile(serial="A", source="simulation", channel="file"))
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            yield client
    finally:
        reset_engine()


def identity(user, tenant="alpha"):
    return {"X-Tenant-Id": tenant, "X-DD-Order-User": user, "X-DD-Order-Token": TOKEN}


def post(api, path, headers, body, status=200):
    response = api.post(path, headers=headers, json=body)
    assert TOKEN not in response.text
    assert response.status_code == status, response.text
    if status == 200:
        return response.json()["order"]


def change(api, ticket, login, action, status=200, **extra):
    payload = dict(action=action, revision=ticket["revision"], note="checked", **extra)
    return post(api, ORDERS + "/" + ticket["id"], identity(login), payload, status)


def test_authorized_history_and_revision(api, caplog):
    ticket = post(api, ORDERS, identity("alice"), {**TICKET, "actor": "forged"})
    assert ticket["state"] == "open"
    change(api, ticket, "bob", "assign", 403, owner="bob", role="dispatcher", actor="alice")
    change(api, ticket, "alice", "assign", 403, owner="cara")
    change(api, ticket, "alice", "assign", 403, owner="ed")
    assigned = change(api, ticket, "alice", "assign", owner="bob")
    change(api, ticket, "alice", "assign", 409, owner="dan")
    change(api, assigned, "dan", "repair", 403, owner="dan", actor="bob")
    change(api, assigned, "alice", "repair", 403)
    review = change(api, assigned, "bob", "repair", actor="cara", repair_minutes=45)
    for action in ("pass", "return"):
        change(api, review, "bob", action, 403, actor="cara", owner="dan")
        change(api, review, "alice", action, 403)
    returned = change(api, review, "cara", "return")
    reviewed = change(api, returned, "bob", "repair", repair_minutes=30)
    closed = change(api, reviewed, "cara", "pass", actor="bob")
    assert closed["state"] == "closed"
    stored = api.get(ORDERS, headers={"X-Tenant-Id": "alpha"}).json()["items"][0]
    assert stored == closed
    assert [(e["action"], e["actor"]) for e in stored["history"]] == [
        ("create", "alice"), ("assign", "alice"), ("repair", "bob"),
        ("return", "cara"), ("repair", "bob"), ("pass", "cara"),
    ]
    assert stored["owner"] == "bob"
    assert stored["history"][2]["repair_minutes"] == 45
    assert stored["repair_minutes"] == 30
    assert TOKEN not in caplog.text


def test_create_with_owner_is_dispatch_and_bound_to_tenant(api):
    body = {**TICKET, "owner": "bob", "user": "alice", "role": "dispatcher"}
    for headers in [identity("ed"), identity("alice", "beta"), identity("cara"), identity("unknown")]:
        post(api, ORDERS, headers, body, 403)
    post(api, ORDERS, identity("alice"), {**body, "owner": "unknown"}, 403)
    ticket = post(api, ORDERS, identity("alice"), body)
    assert ticket["state"] == "assigned"
    assert ticket["history"][0]["actor"] == "alice"
    assert ticket["history"][0]["owner"] == "bob"
    assert post(api, ORDERS, identity("bob"), TICKET) == ticket
    post(api, ORDERS + "/" + ticket["id"], identity("alice", "beta"),
         {"action": "pass", "revision": ticket["revision"], "note": "cross-tenant"}, 404)


def test_spoofed_missing_or_ambiguous_identity(api):
    ticket = post(api, ORDERS, identity("alice"), TICKET)
    payload = dict(action="assign", owner="bob", revision=ticket["revision"], note="ok",
                   username="alice", actor="alice", roles=["dispatcher"])
    for headers in [
        {"X-Tenant-Id": "alpha", "X-Auth-Request-User": "alice", "X-DD-Order-Role": "dispatcher"},
        {"X-Tenant-Id": "alpha", "X-DD-Order-User": "alice", "X-API-Key": TOKEN},
        {"X-Tenant-Id": "alpha", "X-DD-Order-Token": TOKEN},
        {**identity("alice"), "X-DD-Order-Token": "wrong"},
        [*identity("alice").items(), ("X-DD-Order-User", "bob")],
        [*identity("alice").items(), ("X-DD-Order-Token", TOKEN)],
        [*identity("alice").items(), ("X-Tenant-Id", "beta")],
    ]:
        post(api, ORDERS + "/" + ticket["id"], headers, payload, 403)
    assert api.get(ORDERS, headers={"X-Tenant-Id": "alpha"}).json()["items"] == [ticket]


@pytest.mark.parametrize(("key", "value"), [
    ("DD_ORDER_ACCESS", None), ("DD_ORDER_ACCESS", ""), ("DD_ORDER_ACCESS", "bad json"),
    ("DD_ORDER_ACCESS", '{"alpha":{"alice":["dispatcher"],"alice":["reviewer"]}}'),
    ("DD_ORDER_ACCESS", '{"alpha":{"alice":["dispatcher"]},"beta":{"bad":["admin"]}}'),
    ("DD_ORDER_ACCESS", '{"alpha":{"alice":"dispatcher"}}'),
    ("DD_ORDER_PROXY_TOKEN", None), ("DD_ORDER_PROXY_TOKEN", "short"),
    ("DD_API_KEY", TOKEN), ("DD_TENANT_KEYS", json.dumps({"other": TOKEN})),
])
def test_bad_config_never_silently_disables_access(api, monkeypatch, key, value):
    if value is None:
        monkeypatch.delenv(key)
    else:
        monkeypatch.setenv(key, value)
    post(api, ORDERS, identity("alice"), TICKET, 503)


def test_disabled_and_legacy_review(api, monkeypatch):
    monkeypatch.delenv("DD_ORDER_ACCESS")
    monkeypatch.delenv("DD_ORDER_PROXY_TOKEN")
    # A configured proxy must not accidentally use an unconfigured backend.
    post(api, ORDERS, identity("alice"), TICKET, 503)
    headers = {"X-Tenant-Id": "alpha"}
    ticket = post(api, ORDERS, headers, {**TICKET, "owner": "bob", "actor": "spoof"})
    path = ORDERS + "/" + ticket["id"]
    review = post(api, path, headers, dict(action="repair", note="legacy",
                                           revision=ticket["revision"], actor="bob"))
    assert all("actor" not in entry for entry in review["history"])
    monkeypatch.setenv("DD_ORDER_ACCESS", POLICY)
    monkeypatch.setenv("DD_ORDER_PROXY_TOKEN", TOKEN)
    for action in ("pass", "return"):
        change(api, review, "cara", action, 403)

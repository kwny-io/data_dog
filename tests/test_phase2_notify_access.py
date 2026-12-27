"""Exercise notification routes locally, without dispatching any messages."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from data_dog.alerting.notifiers import NotifierRegistry
from data_dog.service.routes.notify import router
from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import AlertDeliveryRow, OncallRotaRow

ONCALL = "/v1/oncall"
HISTORY = "/v1/notifications"
ACK = "/v1/alerts/event-1/ack"
TOKEN = "notify-test-only-" + "a" * 32
TARGET = "https://hooks.invalid/private?token=never-expose"
RECEIPT = "private-receipt-123"
SHIFT = {"domain": "*", "assignee": "一线 张三", "level": 1, "channel": "im",
         "start_at": 1700000000, "end_at": 4102444800}
ALPHA = {"X-Tenant-Id": "alpha"}
BETA = {"X-Tenant-Id": "beta"}
POLICY = json.dumps({"alpha": {"alice": ["dispatcher"], "bob": ["technician"],
                               "cara": ["reviewer"]},
                     "beta": {"alice": ["reviewer"], "dan": ["dispatcher"]}})


def identity(user, tenant="alpha"):
    return {"X-Tenant-Id": tenant, "X-DD-Order-User": user, "X-DD-Order-Token": TOKEN}


def enable(monkeypatch):
    monkeypatch.setenv("DD_ORDER_ACCESS", POLICY)
    monkeypatch.setenv("DD_ORDER_PROXY_TOKEN", TOKEN)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "notification.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("DD_NOTIFY_ENABLED", "0")
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", TARGET)
    monkeypatch.delenv("DD_ORDER_ACCESS", raising=False)
    monkeypatch.delenv("DD_ORDER_PROXY_TOKEN", raising=False)
    monkeypatch.setattr(NotifierRegistry, "send", lambda *_a, **_kw: pytest.fail("unexpected send"))
    reset_engine()
    try:
        init_db(url)
        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            yield client
    finally:
        reset_engine()


def seed(tenant, *, delivery="d1", event="event-1", status="pending", created=100, error=""):
    with session_scope(tenant_id=tenant) as s:
        if not repo.get_alert(s, event, tenant_id=tenant):
            repo.save_alert(s, dict(event_id=event, state="escalated",
                                    component_ref="joint_motor.front"), tenant_id=tenant)
        repo.upsert_delivery(s, tenant_id=tenant, delivery_id=delivery, event_id=event,
                             level=1, channel="im", assignee="bob", status=status,
                             target=TARGET, last_error=error, sent_at=created, ack_deadline=created+30)
        s.get(AlertDeliveryRow, (tenant, delivery)).created_at = created


def rota(tenant="alpha"):
    with session_scope(tenant_id=tenant) as s:
        return repo.list_rota(s, tenant_id=tenant)


def audits(tenant="alpha"):
    with session_scope(tenant_id=tenant) as s:
        return repo.list_audit(s, tenant_id=tenant)


def safe(response, status=200):
    assert response.status_code == status, response.text
    for secret in (TOKEN, TARGET, RECEIPT, "never-expose", '"target"', '"last_error"', '"receipt"'):
        assert secret not in response.text
    return response.json()


def test_legacy_target_preserved_on_edit_never_returned(api, monkeypatch, caplog):
    shift = {**SHIFT, "channel": "webhook"}
    first = safe(api.put(ONCALL, headers=ALPHA, json={**shift, "target": TARGET}))
    safe(api.put(ONCALL, headers=ALPHA, json={**shift, "assignee": "bob"}))
    assert len(rota()) == 1 and rota()[0]["target"] == TARGET
    assert safe(api.get(ONCALL, headers=BETA))["items"] == []
    assert safe(api.get(ONCALL, headers=ALPHA))["resolved"]["assignee"] == "bob"
    for at, active in [(SHIFT["start_at"] - 1, False), (SHIFT["start_at"], True),
                       (SHIFT["end_at"], False)]:
        body = safe(api.get(ONCALL, headers=ALPHA, params={"at": at, "domain": "joint_motor"}))
        assert (body["resolved"] is not None) is active
    enable(monkeypatch)
    edit = safe(api.put(ONCALL, headers=identity("alice"), json={**shift, "assignee": "cara"}))
    assert edit["rota"]["rota_id"] == first["rota"]["rota_id"]
    assert rota()[0]["target"] == TARGET
    safe(api.put(ONCALL, headers=identity("alice"), json=SHIFT), 409)
    for override in ("", TARGET, None):
        safe(api.put(ONCALL, headers=identity("alice"), json={**shift, "target": override}), 403)
    assert rota()[0]["channel"] == "webhook" and rota()[0]["target"] == TARGET
    assert all(secret not in caplog.text + str(audits()) for secret in (TOKEN, TARGET, "never-expose"))


def test_duty_summary_reports_switches_and_respects_the_escalation_limit(api, monkeypatch):
    enable(monkeypatch)
    monkeypatch.setenv("DD_NOTIFY_ENABLED", "0")
    monkeypatch.setenv("DD_NOTIFY_MAX_LEVEL", "1")
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", TARGET)
    safe(api.put(ONCALL, headers=identity("alice"), json={**SHIFT, "level": 2}))
    state = safe(api.get(ONCALL, headers=ALPHA, params={"at": SHIFT["start_at"]}))
    assert state["count"] == 1 and state["resolved"] is None
    assert state["delivery_enabled"] is False and state["default_im_configured"] is True
    assert state["max_level"] == 1
    monkeypatch.setenv("DD_NOTIFY_MAX_LEVEL", "2")
    assert safe(api.get(ONCALL, headers=ALPHA, params={"at": SHIFT["start_at"]}))["resolved"]["level"] == 2


def test_protected_schedule_and_tenant_binding(api, monkeypatch):
    enable(monkeypatch)
    for headers in [identity("bob"), identity("cara"), identity("alice", "beta"),
                    identity("dan"), ALPHA, {**ALPHA, "X-Auth-Request-User": "alice"},
                    {**identity("alice"), "X-DD-Order-Token": "forged"},
                    [*identity("alice").items(), ("X-DD-Order-User", "bob")]]:
        safe(api.put(ONCALL, headers=headers, json=SHIFT), 403)
    assert not rota() and not rota("beta")
    safe(api.put(ONCALL, headers=identity("alice"), json={**SHIFT, "channel": "email"}), 422)
    safe(api.put(ONCALL, headers=identity("alice"), json={**SHIFT, "role": "dispatcher"}), 422)
    saved = safe(api.put(ONCALL, headers=identity("alice"), json=SHIFT))
    assert rota()[0]["target"] == ""  # IM provider resolves the server preset at send time.
    assert saved["rota"] == safe(api.get(ONCALL, headers=ALPHA))["items"][0]
    safe(api.put(ONCALL, headers=identity("dan", "beta"), json={**SHIFT, "assignee": "beta"}))
    assert rota("beta")[0]["assignee"] == "beta"
    assert rota()[0]["assignee"] == SHIFT["assignee"]
    log = audits()
    assert any(e["actor"] == "alice" and e["outcome"] == "allowed" and
               e["action"] == "oncall.put" and e["target"] == saved["rota"]["rota_id"] for e in log)
    assert any(e["actor"] == "bob" and e["outcome"] == "denied" for e in log)
    assert not any(e["actor"] == "alice" and e["reason"] == "http_403" for e in log)


def test_conflicting_insert_cannot_clear_preset(api, monkeypatch, caplog):
    safe(api.put(ONCALL, headers=ALPHA, json={**SHIFT, "target": TARGET}))
    enable(monkeypatch)
    original = Session.get

    def missing_at_first_read(session, entity, *args, **kwargs):
        # Simulate a provisioner inserting the same key after our initial read.
        if entity is OncallRotaRow and kwargs.get("with_for_update"):
            return None
        return original(session, entity, *args, **kwargs)

    monkeypatch.setattr(Session, "get", missing_at_first_read)
    safe(api.put(ONCALL, headers=identity("alice"), json=SHIFT), 409)
    assert rota()[0]["target"] == TARGET
    assert any(e["reason"] == "http_409" for e in audits())
    assert TARGET not in caplog.text


def test_latest_page_filtered_before_limit_and_no_raw_error(api, monkeypatch):
    seed("alpha", delivery="old", created=5)
    seed("alpha", delivery="d2", created=10, status="failed", error=TARGET + RECEIPT)
    seed("alpha", delivery="d3", created=10, status="escalated")
    seed("alpha", delivery="d4", event="event-2", created=11)
    seed("beta", delivery="other", created=12)
    enable(monkeypatch)
    result = safe(api.get(HISTORY, headers=ALPHA, params={"newest": "true", "limit": 2}))
    assert result["count"] == 2
    assert [r["delivery_id"] for r in result["items"]] == ["d4", "d3"]
    assert result["items"][0]["has_error"] is False
    first = safe(api.get(HISTORY, headers=ALPHA, params={"limit": 1}))
    assert first["items"][0]["delivery_id"] == "old"
    filtered = safe(api.get(HISTORY, headers=ALPHA, params={
        "event_id": "event-1", "status": "failed", "newest": True, "limit": 1}))
    item = filtered["items"][0]
    assert item["delivery_id"] == "d2" and item["has_error"] is True
    assert {"level", "sent_at", "attempts", "ack_deadline", "acked_at", "channel",
            "assignee", "status", "created_at", "event_id"} <= item.keys()
    assert safe(api.get(HISTORY, headers=BETA))["count"] == 1


def test_ack_idempotent_personal_and_tenant_scoped(api, monkeypatch, caplog):
    seed("alpha")
    seed("beta")
    seed("beta", delivery="only", event="beta-only")
    enable(monkeypatch)
    safe(api.post("/v1/alerts/beta-only/ack", headers=identity("bob")), 404)
    safe(api.post(ACK, headers=identity("cara"), json={"actor": "alice", "role": "dispatcher"}), 403)
    safe(api.post(ACK, headers={**identity("bob"), "X-DD-Order-Token": "wrong"}), 403)
    safe(api.post(ACK, headers=identity("alice", "beta")), 403)
    assert safe(api.post(ACK, headers=identity("bob")))["acked"] == 1
    stamp = safe(api.get(HISTORY, headers=ALPHA))["items"][0]["acked_at"]
    assert stamp is not None
    assert safe(api.post(ACK, headers=identity("alice")))["acked"] == 0
    assert safe(api.get(HISTORY, headers=ALPHA))["items"][0]["acked_at"] == stamp
    assert all(e["status"] == "pending" for e in safe(api.get(HISTORY, headers=BETA))["items"])
    with session_scope(tenant_id="alpha") as s:
        assert repo.get_alert(s, "event-1", tenant_id="alpha")["state"] == "recovering"
    log = audits()
    results = {(e["actor"], e["detail"]["acked"]) for e in log if e["outcome"] == "allowed"}
    assert results == {("alice", 0), ("bob", 1)}
    assert any(e["actor"] == "cara" and e["outcome"] == "denied" for e in log)
    assert all(e["action"] == "alert.ack" for e in log)
    assert TOKEN not in str(log) + caplog.text
    assert TARGET not in str(log) + caplog.text


def test_legacy_and_partial_configuration(api, monkeypatch):
    seed("alpha")
    safe(api.post(ACK, headers=identity("alice")), 503)
    monkeypatch.setenv("DD_ORDER_ACCESS", POLICY)
    safe(api.post(ACK, headers=ALPHA), 503)
    monkeypatch.delenv("DD_ORDER_ACCESS")
    monkeypatch.setenv("DD_ORDER_PROXY_TOKEN", TOKEN)
    safe(api.put(ONCALL, headers=identity("alice"), json=SHIFT), 503)
    monkeypatch.delenv("DD_ORDER_PROXY_TOKEN")
    assert safe(api.post(ACK, headers=ALPHA))["acked"] == 1
    safe(api.get(ONCALL), 401)
    safe(api.get(HISTORY), 401)
    safe(api.post(ACK), 401)


def test_reject_bad_windows_and_fields_without_reflecting_input(api):
    for invalid in [
        {"start_at": -1}, {"end_at": SHIFT["start_at"]}, {"end_at": 1700000000000},
        {"start_at": float("nan")}, {"end_at": float("inf")}, {"start_at": True},
        {"level": 0}, {"level": 7}, {"level": 1.5}, {"level": True}, {"domain": ""},
        {"domain": "d" * 121}, {"assignee": " "}, {"assignee": "x" * 121},
        {"assignee": TARGET}, {"channel": "arbitrary"}, {"target": "x" * 401},
        {"target": TARGET + "\r\nInjected: value"}, {"receipt": RECEIPT},
    ]:
        safe(api.put(ONCALL, headers={**ALPHA, "content-type": "application/json"},
                     content=json.dumps({**SHIFT, **invalid})), 422)
    safe(api.put(ONCALL, headers=ALPHA, json=[TARGET]), 422)
    for at in ("NaN", "inf", "-1", "1700000000000"):
        safe(api.get(ONCALL, headers=ALPHA, params={"at": at}), 422)
    for invalid in ({"limit": 0}, {"limit": 501}, {"status": "unknown"}, {"event_id": "a" * 81}):
        safe(api.get(HISTORY, headers=ALPHA, params=invalid), 422)
    assert rota() == []

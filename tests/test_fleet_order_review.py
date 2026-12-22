"""Work orders opened before on-call acknowledgement or device registration."""
import pytest
from fastapi import HTTPException

from data_dog.alerting.outbox import make_device_ref
from data_dog.service.fleet import Profile, register
from data_dog.service.routes.feedback import submit_feedback
from data_dog.service.routes.fleet import Change, Order, new_order, transition
from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope


@pytest.fixture()
def database(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'review.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    reset_engine()
    init_db(url)
    yield
    reset_engine()


@pytest.mark.parametrize("target", ["recovering", "resolved", "closed"])
def test_finish_after_ack(database, target):
    tenant = "t1"
    event = "e1"
    component = "joint_motor.front_left_hip"
    with session_scope(tenant_id=tenant) as s:
        repo.save_alert(s, dict(event_id=event, state="escalated", component_ref=component,
                                device_ref=make_device_ref("fleet.live.A")), tenant_id=tenant)
    request = Order(device_id="unused", component=component, event_id=event,
                    title="test", owner="tech")
    order = new_order(request, tenant)["order"]
    with session_scope(tenant_id=tenant) as s:
        register(s, tenant, Profile(serial="A", source="live", channel="file"))
    assert new_order(request, tenant)["order"]["id"] == order["id"]
    with session_scope(tenant_id=tenant) as s:
        for state in ["recovering", "resolved", "closed"]:
            repo.set_alert_state(s, tenant_id=tenant, event_id=event, to_state=state, reason="ack")
            if state == target:
                break
        if target == "closed":
            repo.save_feedback(s, tenant_id=tenant, event_id=event, kind="repaired")
    for action in ["repair", "pass"]:
        change = Change(revision=order["revision"], action=action, note="checked")
        order = transition(order["id"], change, tenant)["order"]
    assert order["state"] == "closed"
    with pytest.raises(HTTPException) as exc:
        submit_feedback({"event_id": event, "kind": "repaired"}, tenant)
    assert exc.value.status_code == 409
    with session_scope(tenant_id=tenant) as s:
        alert = repo.get_alert(s, event, tenant_id=tenant)
        assert [step["to"] for step in alert["history"]] == ["recovering", "resolved", "closed"]
        assert len(repo.list_feedback_for_event(s, tenant_id=tenant, event_id=event)) == 1

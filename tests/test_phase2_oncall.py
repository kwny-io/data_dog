"""值班交接演练。只操作临时 SQLite，时钟和投递渠道均由测试提供。"""
from dataclasses import dataclass
from unittest.mock import Mock

import pytest

from data_dog.alerting.escalation import EscalationEngine, make_delivery_id
from data_dog.alerting.lifecycle import AlertEvent
from data_dog.alerting.notifiers import DeliveryResult, NotifierRegistry
from data_dog.alerting.oncall import make_rota_id
from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope

TENANT = "oncall-drill"


@dataclass
class Clock:
    now: float = 1000

    def __call__(self):
        return self.now


@pytest.fixture
def drill(monkeypatch, tmp_path):
    url = f"sqlite:///{(tmp_path / 'oncall.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("DD_NOTIFY_ENABLED", "0")
    monkeypatch.setenv("DD_NOTIFY_MAX_LEVEL", "3")
    monkeypatch.setenv("DD_NOTIFY_ACK_SLA_S", "10")
    monkeypatch.setenv("DD_NOTIFY_SLA_L2_S", "20")
    monkeypatch.setenv("DD_NOTIFY_SLA_L3_S", "30")
    reset_engine()
    init_db(url)
    clock = Clock()
    adapter = Mock()
    adapter.send.return_value = DeliveryResult(True, receipt="simulated")
    registry = NotifierRegistry(notifiers={"im": adapter})
    yield EscalationEngine(clock=clock, registry=registry), clock, adapter.send
    reset_engine()


def _shift(name, level=1, start=900, end=2000):
    with session_scope(tenant_id=TENANT) as session:
        repo.upsert_rota(
            session, tenant_id=TENANT, rota_id=make_rota_id("joint_motor", level, start),
            domain="joint_motor", level=level, assignee=name, start_at=start, end_at=end,
            channel="im",
        )


def _alert(event_id="sim-1"):
    alert = AlertEvent(
        event_id=event_id, idempotency_key=f"drill-{event_id}", state="confirmed",
        component_ref="joint_motor.front_hip", device_ref="sim-device",
        event_type="overheat", severity="critical", summary="演练过热",
    )
    with session_scope(tenant_id=TENANT) as session:
        repo.save_alert(session, alert, tenant_id=TENANT)
        return repo.get_alert(session, event_id, tenant_id=TENANT)


def _rows():
    with session_scope(tenant_id=TENANT) as session:
        rows = repo.list_deliveries(session, tenant_id=TENANT)
    return sorted(rows, key=lambda row: row["level"])


def test_handover_and_escalation_use_the_shift_at_dispatch_time(drill):
    engine, clock, send = drill
    _shift("甲", end=1005)
    _shift("乙", start=1005)
    _shift("丙", level=2, end=1010)
    _shift("丁", level=2, start=1010)
    assert engine.dispatch(tenant_id=TENANT, alert=_alert()).assignee == "甲"
    clock.now = 1005
    assert engine.dispatch(tenant_id=TENANT, alert=_alert("sim-2")).assignee == "乙"
    clock.now = 1009
    assert engine.sweep_once()["scanned"] == 0
    clock.now = 1010
    assert engine.sweep_once()["escalated"] == 1
    assert [(call.args[0].event_id, call.kwargs["route"].assignee)
            for call in send.call_args_list] == [("sim-1", "甲"), ("sim-2", "乙"), ("sim-1", "丁")]


def test_explicit_retry_reuses_failed_attempt_and_clears_error(drill):
    engine, clock, send = drill
    _shift("甲")
    alert = _alert()
    send.side_effect = [DeliveryResult(False, detail="simulated_failure"), DeliveryResult(True)]
    first = engine.dispatch(tenant_id=TENANT, alert=alert)
    assert not first.ok
    row, = _rows()
    assert (row["status"], row["attempts"], row["last_error"]) == ("pending", 1, "simulated_failure")
    clock.now = 1004
    assert engine.sweep_once()["scanned"] == 0
    send.assert_called_once()
    retry = engine.dispatch(tenant_id=TENANT, alert=alert)
    assert retry.ok and retry.delivery_id == first.delivery_id == make_delivery_id("sim-1", 1)
    row, = _rows()
    assert (row["attempts"], row["sent_at"], row["ack_deadline"], row["last_error"]) == (2, 1004, 1014, "")
    assert send.call_count == 2


def test_sweep_replay_and_repeated_ack_stop_at_the_active_level(drill):
    engine, clock, send = drill
    _shift("甲")
    _shift("乙", level=2)
    _shift("丙", level=3)
    alert = _alert()
    assert engine.dispatch(tenant_id=TENANT, alert=alert).ok
    clock.now = 1010
    assert engine.sweep_once()["escalated"] == 1
    assert engine.sweep_once()["scanned"] == 0
    assert not engine.dispatch(tenant_id=TENANT, alert=alert).ok
    assert engine.ack(tenant_id=TENANT, event_id="sim-1") == 1
    assert engine.ack(tenant_id=TENANT, event_id="sim-1") == 0
    clock.now = 1100
    assert engine.sweep_once()["scanned"] == 0
    assert not engine.dispatch(tenant_id=TENANT, alert=alert).ok
    first, second = _rows()
    assert (first["status"], second["status"], second["acked_at"]) == ("escalated", "acked", 1010)
    assert second["ack_deadline"] == 1030
    assert send.call_count == 2


def test_final_deadline_ends_chain_without_resending(drill):
    engine, clock, send = drill
    for level in (1, 2, 3):
        _shift(f"值班组{level}", level=level)
    engine.dispatch(tenant_id=TENANT, alert=_alert())
    for clock.now in (1010, 1030):
        assert engine.sweep_once()["escalated"] == 1
    clock.now = 1060
    assert engine.sweep_once()["failed"] == 1
    assert engine.sweep_once()["scanned"] == 0
    assert [row["status"] for row in _rows()] == ["escalated", "escalated", "failed"]
    assert send.call_count == 3


def test_missing_shift_must_not_skip_past_escalation_limit(drill, monkeypatch):
    engine, clock, send = drill
    monkeypatch.setenv("DD_NOTIFY_MAX_LEVEL", "2")
    _shift("甲")
    _shift("丙", level=3)
    assert engine.dispatch(tenant_id=TENANT, alert=_alert()).ok
    clock.now = 1010
    assert engine.sweep_once()["no_next_level"] == 1
    assert engine.sweep_once()["scanned"] == 0
    row, = _rows()
    assert row["status"] == "escalated" and row["last_error"]
    send.assert_called_once()


def test_first_dispatch_cannot_fall_back_above_limit(drill, monkeypatch):
    engine, _, send = drill
    monkeypatch.setenv("DD_NOTIFY_MAX_LEVEL", "2")
    _shift("丙", level=3)
    assert engine.dispatch(tenant_id=TENANT, alert=_alert()).reason == "no_oncall"
    assert not _rows()
    send.assert_not_called()

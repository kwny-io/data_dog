"""Use only private, temporary queue directories and a private registry."""
import sqlite3
import time
from types import SimpleNamespace

import pytest

from data_dog import fleet_spool, fleet_worker
from data_dog.fleet_spool import FleetSpool
from data_dog.fleet_worker import Collector
from data_dog.service.fleet import Profile, heartbeat, register
from data_dog.storage.db import init_db, session_scope
from data_dog.storage.models import FleetDevice
from data_dog.stream.base import QueueSource

TENANT = "site-a"
KEY = "fleet.simulation.A"


@pytest.fixture
def site(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'registry.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "local"))
    monkeypatch.setenv("DD_FLEET_HANDOFF_DIR", str(tmp_path / "old"))
    monkeypatch.setenv("DD_FLEET_HANDOFF_FROM", "old")
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", KEY)
    monkeypatch.setenv("DD_FLEET_SPOOL_MIB", "1")
    monkeypatch.setenv("DD_STREAM_MQTT_URL", "")
    monkeypatch.setattr(Collector, "open", lambda self, spec: QueueSource())
    init_db(url)
    with session_scope(tenant_id=TENANT) as s:
        register(s, TENANT, Profile(channel="dds", enabled=True, source="simulation", serial="A"))
    collectors = []

    def receiver():
        worker = Collector(TENANT, "new-process", spool_id="new")
        collectors.append(worker)
        return worker

    def old(tenant=TENANT):
        with monkeypatch.context() as env:
            env.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "old"))
            return FleetSpool(tenant, "old")

    yield receiver, old
    for collector in collectors:
        collector.spool.close()


def test_restart_resume_replay_and_untouched_source(site, tmp_path, monkeypatch):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": str(i)} for i in range(51)])
    donor.append(KEY, 2, [{"event_id": "different revision"}])
    donor.append("fleet.live.A", 1, [{"event_id": "different device"}])
    donor.close()
    source = next((tmp_path / "old").glob("*/queue.sqlite3"))
    original = source.read_bytes()
    deliveries = []

    def ingest(s, tenant, key, events, *, node, revision, replayed, auth):
        assert (tenant, key, node, revision, replayed) == (TENANT, KEY, "new-process", 1, True)
        deliveries.extend(e["event_id"] for e in events)
        return {"accepted": len(events)}

    monkeypatch.setattr(fleet_worker, "ingest", ingest)
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 48
    assert worker.status()["handoff"]["copied"] == 48
    worker.consume()
    worker.consume()
    assert deliveries == [str(i) for i in range(48)]
    worker.spool.close()
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 3
    worker.consume()
    worker.consume()
    worker.sync()
    assert worker.status()["backlog"] == 0
    assert deliveries == [str(i) for i in range(51)]
    assert source.read_bytes() == original


def test_locked_source_and_recent_heartbeat_are_never_taken(site):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "one"}])
    worker = receiver()
    try:
        worker.sync()
        assert not worker.status()["backlog"]
        assert worker.status()["handoff"]["state"] == "unavailable"
        donor.append(KEY, 1, [{"event_id": "two"}])
    finally:
        donor.close()
    with session_scope(tenant_id=TENANT) as s:
        heartbeat(s, TENANT, "old-process", {"spool_id": "old"})
    worker.sync()
    assert worker.status()["handoff"]["state"] == "source_online"
    assert not worker.status()["backlog"]
    with session_scope(tenant_id=TENANT) as s:
        heartbeat(s, TENANT, "old-process", {"spool_id": "old", "stopped": True})
    worker.sync()
    assert worker.status()["backlog"] == 2


def test_only_current_owner_and_matching_envelopes(site):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "dead"}])
    donor.defer(donor.head(KEY, 1, 1), "invalid_event")
    donor.append(KEY, 1, [{"event_id": "x", "tenant_id": "other"},
                          {"event_id": "y", "device_sn": "B"},
                          {"event_id": "z", "device_sn": "A"}])
    donor.close()
    with session_scope(tenant_id=TENANT) as s:
        device = s.get(FleetDevice, (TENANT, KEY))
        device.owner = "someone-else"
        device.lease_until = time.time() + 600
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 0
    with session_scope(tenant_id=TENANT) as s:
        s.get(FleetDevice, (TENANT, KEY)).lease_until = 0
    worker.sync()
    assert worker.status()["backlog"] == 1
    assert worker.status()["handoff"]["skipped"] == 2
    assert worker.spool.head(KEY, 1, 10).events == [{"event_id": "z", "device_sn": "A"}]


def test_misplaced_foreign_spool_fails_closed(site, tmp_path):
    receiver, old = site
    foreign = old("other")
    foreign.append(KEY, 1, [{"event_id": "foreign"}])
    foreign.close()
    wrong = next((tmp_path / "old").glob("*/queue.sqlite3"))
    local = old()
    local.close()
    target = next(path for path in (tmp_path / "old").glob("*/queue.sqlite3") if path != wrong)
    target.write_bytes(wrong.read_bytes())
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 0
    assert worker.status()["handoff"]["state"] == "unavailable"


def test_quota_and_failed_commit_do_not_advance_checkpoint(site):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "one"}, {"event_id": "two"}])
    donor.close()
    worker = receiver()
    worker.spool.limit = 255
    worker.sync()
    assert not worker.status()["backlog"]
    worker.spool.limit = 1048576
    db = worker.spool._db
    db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON queue
                  WHEN (SELECT count(*) FROM queue)>0 BEGIN SELECT RAISE(ABORT,'full'); END""")
    worker.sync()
    assert not worker.status()["backlog"]
    db.execute("DROP TRIGGER simulate_failure")
    worker.sync()
    assert worker.status()["backlog"] == 2


def test_default_disabled_and_unmarked_source_refused(site, tmp_path, monkeypatch):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "x"}])
    donor.close()
    monkeypatch.delenv("DD_FLEET_HANDOFF_FROM")
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 0
    worker.spool.close()
    path = next((tmp_path / "old").glob("*/queue.sqlite3"))
    db = sqlite3.connect(path)
    try:
        db.execute("DROP TABLE spool_identity")
    finally:
        db.close()
    monkeypatch.setenv("DD_FLEET_HANDOFF_FROM", "old")
    worker = receiver()
    worker.sync()
    assert worker.status()["backlog"] == 0
    assert worker.status()["handoff"]["state"] == "unavailable"


def test_expired_during_copy_rolls_back_batch_and_can_resume(site, monkeypatch):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "first"}])
    donor.close()
    worker = receiver()
    with monkeypatch.context() as m:
        m.setattr(fleet_spool, "time", SimpleNamespace(time=lambda: time.time() + 300))
        worker.sync()
        assert worker.status()["backlog"] == 0
    worker.sync()
    assert worker.status()["backlog"] == 1


def test_fresh_spool_with_reused_node_id_has_its_own_cursor(site, tmp_path, monkeypatch):
    receiver, old = site
    donor = old()
    donor.append(KEY, 1, [{"event_id": "first"}])
    donor.close()
    worker = receiver()
    worker.sync()
    worker.spool.close()
    root = str(tmp_path / "replacement")
    with monkeypatch.context() as env:
        env.setenv("DD_FLEET_SPOOL_DIR", root)
        donor = FleetSpool(TENANT, "old")
        donor.append(KEY, 1, [{"event_id": "second"}])
        donor.close()
    monkeypatch.setenv("DD_FLEET_HANDOFF_DIR", root)
    worker = receiver()
    worker.sync()
    assert worker.spool.head(KEY, 1, 10).events == [
        {"event_id": "first"}, {"event_id": "second"}]

"""Collector failure paths with private SQLite state and in-memory inputs."""
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from data_dog import fleet_spool, fleet_worker
from data_dog.fleet.operations import Profile, register
from data_dog.storage.db import init_db, session_scope
from data_dog.storage.models import FleetDevice, FleetNode
from data_dog.stream.base import QueueSource, StreamMessage

KEY = "fleet.simulation.A"


@pytest.fixture
def collector(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "worker.sqlite").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "spool"))
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", KEY)
    for key in ("MIRROR_DIR", "HANDOFF_DIR", "HANDOFF_FROM", "CAPACITY"):
        monkeypatch.delenv("DD_FLEET_" + key, raising=False)
    init_db(url)
    with session_scope(tenant_id="site") as s:
        register(s, "site", Profile(serial="A", source="simulation", channel="dds", enabled=True))
    worker = fleet_worker.Collector("site", "edge")
    monkeypatch.setattr(worker, "open", lambda spec: QueueSource())
    try:
        yield worker
    finally:
        worker.spool.close()


def test_failed_source_start_still_drains_backlog_and_releases_lease(collector, monkeypatch):
    collector.spool.append(KEY, 1, [{"event_id": "sample"}])
    upload = Mock(return_value={"accepted": 1})
    monkeypatch.setattr(fleet_worker, "ingest", upload)
    monkeypatch.setattr(collector, "open", Mock(side_effect=OSError("source down")))
    collector.sync()
    upload.assert_called_once()
    assert upload.call_args.kwargs["replayed"] is True
    assert collector.status()["backlog"] == 0 and collector.replayed == 1
    assert collector.errors == {KEY: "OSError"}
    with session_scope(tenant_id="site") as s:
        row = s.get(FleetDevice, ("site", KEY))
        assert row.owner == "" and row.lease_until == 0


def test_permanent_rejection_isolated_without_losing_good_neighbor(collector, monkeypatch):
    collector.sync()
    now = 1000
    monkeypatch.setattr(fleet_spool, "time", SimpleNamespace(time=lambda: now))
    events = [{"event_id": "bad"}, {"event_id": "good"}]
    collector.spool.append(KEY, 1, events)
    collector.spool.turn()
    batches = []

    def upload(session, tenant, device, batch, **kwargs):
        ids = [event["event_id"] for event in batch]
        batches.append(ids)
        if "bad" in ids:
            raise HTTPException(422)
        return {"accepted": len(batch)}

    monkeypatch.setattr(fleet_worker, "ingest", upload)
    collector.consume()
    assert batches == [["bad", "good"]]
    for seconds in (1, 2, 4):
        collector.consume()
        assert collector.status()["quarantined"] == 0
        before = len(batches)
        collector.consume()
        assert len(batches) == before  # Deferred until the retry deadline.
        now += seconds
    collector.consume()
    assert collector.status()["quarantined"] == collector.rejected == 1
    collector.consume()
    assert batches == [["bad", "good"], *[["bad"]] * 4, ["good"]]
    assert collector.status()["backlog"] == 0 and collector.replayed == 1
    assert not collector.errors


def test_capture_reports_disk_failure_then_clears_only_the_error(collector, monkeypatch):
    collector.sync()
    _, source = collector.sources[KEY]
    source.push(StreamMessage({"event_id": "lost"}, None))
    with monkeypatch.context() as patch:
        patch.setattr(collector.spool, "append", Mock(side_effect=OSError("disk full")))
        collector.consume(online=False)
    assert collector.status()["errors"] == {KEY: "OSError"}
    source.push(StreamMessage({"event_id": "saved"}, None))
    collector.consume(online=False)
    status = collector.status()
    assert status["errors"] == {}
    assert status["backlog"] == status["dropped"] == 1


def test_worker_reconnects_without_marking_buffered_data_live(collector, monkeypatch):
    collector.sync()
    _, source = collector.sources[KEY]
    source.push(StreamMessage({"event_id": "during-outage"}, None))
    upload = Mock(return_value={"accepted": 1})
    monkeypatch.setattr(fleet_worker, "ingest", upload)
    sync = collector.sync
    calls = 0

    def reconnect():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("central database offline")
        sync()

    # Advance one sync interval, then interrupt the loop through its normal shutdown path.
    clock = 100

    def advance(seconds):
        nonlocal clock
        if clock == 100:
            upload.assert_not_called()
            assert collector.status()["backlog"] == 1
            clock += 6
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(collector, "sync", reconnect)
    monkeypatch.setattr(fleet_worker, "time", SimpleNamespace(
        monotonic=lambda: clock, sleep=advance, time=time.time))
    with pytest.raises(KeyboardInterrupt):
        collector.run()
    upload.assert_called_once()
    assert upload.call_args.kwargs["replayed"] is True
    with session_scope(tenant_id="site") as s:
        device = s.get(FleetDevice, ("site", KEY))
        assert device.owner == "" and device.lease_until == 0
        stopped = s.get(FleetNode, ("site", "edge")).details
        assert stopped["stopped"] and stopped["devices"] == []
        assert stopped["replayed"] == 1 and stopped["backlog"] == 0

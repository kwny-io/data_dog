"""Mirror failure and failover tests use temporary directories, never a network mount."""
import sqlite3
import time
from contextlib import closing

import pytest

from data_dog import fleet_mirror
from data_dog.fleet_spool import FleetSpool, _scope
from data_dog.fleet_worker import Collector
from data_dog.service.fleet import Profile, register
from data_dog.storage.db import init_db, session_scope
from data_dog.stream.base import QueueSource

KEY = "fleet.simulation.A"


@pytest.fixture
def site(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'registry.db').as_posix()}"
    root = tmp_path / "mirror"
    root.mkdir()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "host-a"))
    monkeypatch.setenv("DD_FLEET_MIRROR_DIR", str(root))
    monkeypatch.setenv("DD_FLEET_MIRROR_INTERVAL_S", "20")
    monkeypatch.setenv("DD_FLEET_HANDOFF_DIR", str(root))
    monkeypatch.setenv("DD_FLEET_HANDOFF_FROM", "a")
    monkeypatch.setenv("DD_FLEET_HANDOFF_MAX_AGE_S", "3600")
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", KEY)
    monkeypatch.setenv("DD_STREAM_MQTT_URL", "")
    monkeypatch.setattr(Collector, "open", lambda self, spec: QueueSource())
    init_db(url)
    with session_scope(tenant_id="demo") as s:
        register(s, "demo", Profile(serial="A", channel="dds", source="simulation", enabled=True))
    source = Collector("demo", "a-process", spool_id="a")
    source.spool.append(KEY, 1, [{"event_id": "1"}])
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(tmp_path / "host-b"))
    receiver = Collector("demo", "b-process", spool_id="b")
    try:
        yield source, receiver, root / _scope("demo", "a") / "queue.sqlite3"
    finally:
        receiver.spool.close()
        source.spool.close()


def test_consistent_snapshot_recovered_on_second_host(site):
    source, receiver, path = site
    source.mirror.publish()
    info = source.status()["mirror"]
    assert info["enabled"] and info["state"] == "ready"
    assert info["interval_s"] == 20 and info["last_success"] > 0
    assert info["bytes"] == path.stat().st_size
    source.spool.append(KEY, 1, [{"event_id": "2"}])
    receiver.sync()
    assert receiver.status()["backlog"] == 1
    source.mirror.publish()
    receiver.sync()
    receiver.sync()
    assert receiver.spool.head(KEY, 1, 10).events == [{"event_id": "1"}, {"event_id": "2"}]
    assert source.status()["backlog"] == 2


def test_interrupted_replace_keeps_previous_and_retries(site, monkeypatch):
    source, receiver, path = site
    source.mirror.publish()
    previous = path.read_bytes()
    timestamp = source.status()["mirror"]["last_success"]
    source.spool.append(KEY, 1, [{"event_id": "2"}])

    def broken(*args):
        raise OSError("remote unavailable")

    with monkeypatch.context() as env:
        env.setattr(fleet_mirror.os, "replace", broken)
        source.mirror.publish()
    assert path.read_bytes() == previous
    assert not list(path.parent.glob("*.tmp"))
    status = source.status()["mirror"]
    assert status["state"] == "failed" and status["failures"] == 1
    assert status["last_success"] == timestamp
    receiver.sync()
    assert receiver.status()["backlog"] == 1
    source.mirror.publish()
    receiver.sync()
    assert receiver.status()["backlog"] == 2


def test_same_id_different_host_or_concurrent_publisher_cannot_overwrite(site):
    source, _, path = site
    source.mirror.publish()
    previous = path.read_bytes()
    other = Collector("demo", "a-duplicate", spool_id="a")
    try:
        other.mirror.publish()
        assert other.status()["mirror"]["state"] == "conflict"
    finally:
        other.spool.close()
    with closing(sqlite3.connect(path.parent / "publisher.sqlite3")) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        source.mirror.publish()
        assert source.status()["mirror"]["state"] == "conflict"
    assert path.read_bytes() == previous


@pytest.mark.parametrize("age", [3601, -3600])
def test_expired_or_future_snapshot_refused(site, age):
    source, receiver, path = site
    source.mirror.publish()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE mirror_snapshot SET captured=?", (time.time() - age,))
    receiver.sync()
    assert receiver.status()["handoff"]["state"] == "stale"
    assert receiver.status()["backlog"] == 0


def test_mirror_cannot_be_used_as_local_queue(site, monkeypatch):
    source, _, path = site
    source.mirror.publish()
    before = path.read_bytes()
    monkeypatch.setenv("DD_FLEET_SPOOL_DIR", str(path.parent.parent))
    with pytest.raises(ValueError):
        FleetSpool("demo", "a")
    assert path.read_bytes() == before


def test_disabled_missing_and_overlapping_roots(site, monkeypatch, tmp_path):
    source, _, _ = site
    monkeypatch.delenv("DD_FLEET_MIRROR_DIR")
    disabled = fleet_mirror.FleetMirror(source.spool)
    disabled.publish()
    assert disabled.status()["state"] == "disabled"
    missing = tmp_path / "not-mounted"
    monkeypatch.setenv("DD_FLEET_MIRROR_DIR", str(missing))
    mirror = fleet_mirror.FleetMirror(source.spool)
    mirror.publish()
    assert not missing.exists()
    assert mirror.status()["state"] == "failed"
    monkeypatch.setenv("DD_FLEET_MIRROR_DIR", str(tmp_path / "host-a"))
    mirror = fleet_mirror.FleetMirror(source.spool)
    mirror.publish()
    assert mirror.status()["state"] == "conflict"
    assert source.status()["backlog"] == 1

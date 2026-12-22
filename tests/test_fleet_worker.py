"""Collector tests with a fake DDS frame and local queues only."""
from types import SimpleNamespace

from data_dog import fleet_worker
from data_dog.fleet_worker import Collector, LowStateSource
from data_dog.service.fleet import Profile, register
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, FleetNode
from data_dog.stream.base import QueueSource


def test_downsampled_frames_have_consecutive_joint_sequences(monkeypatch):
    import json

    source = LowStateSource.__new__(LowStateSource)
    QueueSource.__init__(source)
    source.last, source.sequence, source.firmware = float("-inf"), 0, "3.2.1"
    frame = SimpleNamespace(imu_state=SimpleNamespace(rpy=[0, 0, 0]),
                            motor_state=[SimpleNamespace(temperature=60, tau_est=1, q=0)] * 12)
    clock = iter([0, .05, .21, .42])
    monkeypatch.setattr(fleet_worker, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    for tick in (1, 26, 106):
        frame.tick = tick
        source.receive(frame)
    messages = source.poll(0)
    assert len(messages) == 24
    assert "operating_condition" not in json.loads(messages[0].payload["payload_inline"])
    assert [m.payload["sequence"] for m in messages] == [1] * 12 + [2] * 12
    assert "-106-" in messages[-1].payload["event_id"]
    frame.motor_state = []
    source.receive(frame)
    assert source.dropped == 12


def test_failed_poll_releases_lease_and_keeps_drop_count(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'worker.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_FLEET_DDS_DEVICE", "fleet.simulation.A")
    reset_engine()
    init_db(url)
    try:
        with session_scope(tenant_id="demo") as s:
            register(s, "demo", Profile(serial="A", channel="dds", source="simulation",
                                       enabled=True))
        collector = Collector("demo", "one")
        source = QueueSource()
        source.dropped = 7

        def broken(*args):
            raise OSError

        monkeypatch.setattr(source, "poll", broken)
        monkeypatch.setattr(source, "close", broken)
        monkeypatch.setattr(collector, "open", lambda spec: source)
        collector.sync()
        collector.consume()
        assert collector.errors == {"fleet.simulation.A": "OSError"}
        with session_scope(tenant_id="demo") as s:
            device = s.query(FleetDevice).one()
            assert not device.owner
            device.enabled = 0
        collector.sync()
        with session_scope(tenant_id="demo") as s:
            details = s.query(FleetNode).one().details
            assert details["dropped"] == 7 and not details["devices"] and not details["errors"]
    finally:
        reset_engine()

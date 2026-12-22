"""Risk review uses temporary storage and synthetic warning sequences only."""
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from data_dog.service.fleet_monitor import record
from data_dog.service.routes import fleet_monitor as route
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice, FleetWarning

NOW = int(time.time())
PART = "joint_motor.front_left_hip"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "risk.db").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    reset_engine()
    init_db(url)
    try:
        yield
    finally:
        reset_engine()


def add(s, serial, source="simulation", tenant="local", channel="file"):
    d = FleetDevice(tenant_id=tenant, device_id=f"fleet.{source}.{serial}", serial=serial,
                    channel=channel, source=source, enabled=1, revision=1,
                    config={"temperature": 80, "name": "Dog " + serial})
    s.add(d)
    s.flush()
    return d


def readings(s, d, values, at, written):
    samples = [SimpleNamespace(event_id=f"{d.serial}-{i}", component_ref=PART,
                               occurred_at=datetime.fromtimestamp(at+i, timezone.utc).isoformat(),
                               metrics={"temperature": value})
               for i, value in enumerate(values)]
    record(s, d, samples, written, d.channel == "file")


def report(source="simulation", offset=0, limit=10):
    return route.risks(tenant="local", source=source, days=7, offset=offset, limit=limit)


def test_old_simulation_replay_ranks_recurrence_once_per_recovery(db):
    with session_scope(tenant_id="local") as s:
        readings(s, add(s, "A"), [90, 91, 92, 62, 88, 89, 62, 93], NOW - 900000, NOW)
        readings(s, add(s, "B"), [92] * 22, NOW - 900000, NOW)
        readings(s, add(s, "C"), [40], NOW, NOW)
        readings(s, add(s, "D"), [90], NOW - 900000, NOW - 900000)
        readings(s, add(s, "A", source="live", channel="http"), [92], NOW, NOW)
    with session_scope(tenant_id="foreign") as s:
        readings(s, add(s, "A", tenant="foreign"), [90, 50, 80], NOW, NOW)
    page = report(limit=1)
    assert page["total"] == 2
    top = page["items"][0]
    assert top["device_id"] == "fleet.simulation.A"
    assert top["live"] == top["live_urgent"] == 0
    assert top["replay"] == top["total"] == top["urgent"] == 3
    assert top["repeats"] == 2 and top["repeated_groups"] == 1
    clue = top["clues"][0]
    assert clue["mode"] == "replay" and clue["repeats"] == 2
    assert clue["component"] == PART and clue["start"] == NOW - 900000 + 7
    assert clue["peak"] == 93 and clue["limit"] == 80
    second = report(offset=1, limit=1)["items"][0]
    assert second["repeats"] == 0 and second["total"] == 1
    assert report("live")["items"][0]["device_id"] == "fleet.live.A"


def test_stale_and_archived_frames_never_count_as_current_or_recurrence(db):
    now = int(time.time())
    with session_scope(tenant_id="local") as s:
        readings(s, add(s, "S", channel="http"), [91], now - 90, now - 90)
        readings(s, add(s, "Z", channel="http"), [93], now, now)
        archived = add(s, "D", channel="http")
        readings(s, archived, [92, 60, 90], now - 50, now)
        archived.revision = 2
        readings(s, add(s, "X", channel="http"), [96], now - 120, now)
    page = report()
    assert page["items"][0]["serial"] == "Z"
    rows = {r["serial"]: r for r in page["items"]}
    assert rows["Z"]["live_urgent"] == rows["Z"]["live"] == 1
    assert rows["S"]["clues"][0]["mode"] == "stale"
    for name in ("D", "X"):
        assert rows[name]["live"] == rows[name]["repeats"] == 0
        assert rows[name]["clues"][0]["mode"] == "archive"


def test_missing_recovery_and_different_signals_do_not_inflate_repeat_count(db):
    now = int(time.time())
    with session_scope(tenant_id="local") as s:
        d = add(s, "A")
        for i, (signal, recovered) in enumerate([("temperature", None),
                                                  ("temperature", now-2), ("torque", None)]):
            s.add(FleetWarning(tenant_id="local", warning_id=str(i), device_id=d.device_id,
                               component=PART, signal=signal, started=now-20+i*4, updated=now,
                               state="recovered", level="watch",
                               details={"revision": 1, "replayed": True, "recovered": recovered}))
    row = report()["items"][0]
    assert row["repeats"] == 0 and len(row["clues"]) == 2

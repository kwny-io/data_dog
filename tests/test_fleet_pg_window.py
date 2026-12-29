"""Fleet window and keyset pagination invariants on isolated telemetry."""
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from data_dog.data_plane.chain import WindowBuffer
from data_dog.fleet import operations as ops
from data_dog.storage.models import TelemetryEventRow

DEVICE = "fleet.simulation.A"
PART = "joint_motor.front_left_hip"
EPOCH = "1970-01-01T00:00:00.000000+00:00"


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import fleet_stress as stress

    with stress._sandbox(tmp_path, 1000) as url, stress._local_sessions(url) as sessions:
        with sessions.begin() as s:
            device = ops.register(s, "tenant", ops.Profile(
                serial="A", source="simulation", channel="http", enabled=True))
            yield s, device, stress


def sample(eid, *, tenant="tenant", device=DEVICE, stamp=EPOCH, day=1, **metrics):
    return TelemetryEventRow(tenant_id=tenant, device_sn=device, event_id=eid,
                             occurred_at=stamp, created_day=day, component_ref=PART,
                             metrics=metrics)


@pytest.mark.parametrize("replayed", [True, False])
def test_window_keeps_limit_order_revision_replay_and_zero_time(fleet, monkeypatch, replayed):
    s, device, stress = fleet
    # The limit applies before revision and replay filtering, even on timestamp ties.
    for i in range(361):
        s.add(sample(f"old-{i:03}", _fleet_sequence=i, _fleet_replayed=int(i == 7),
                     _fleet_revision=device.revision + int(i == 3)))
    s.add_all([sample("z-other", tenant="other"), sample("z-live", device="fleet.live.A")])
    seen = []
    push = WindowBuffer.push

    def observe(self, key, metrics, occurred_at_s=None, sequence=None):
        seen.append((key, occurred_at_s, sequence))
        return push(self, key, metrics, occurred_at_s, sequence)

    monkeypatch.setattr(WindowBuffer, "push", observe)
    batch = stress._events("A", 0, 1)
    parsed = []
    parse = ops._parse_time

    def observe_time(value):
        parsed.append(value)
        return parse(value)

    monkeypatch.setattr(ops, "_parse_time", observe_time)
    auth = {"device_sn": DEVICE, "tenant_id": "tenant"}
    result = ops.ingest(s, "tenant", DEVICE, batch, auth=auth, replayed=replayed)
    assert result["accepted"] == 12
    assert seen[:-12] == [(f"{DEVICE}|{PART}", 0.0, i) for i in range(1, 361)
                          if i != 3 and (replayed or i != 7)]
    assert parsed.count(EPOCH) == parsed.count(batch[0]["occurred_at"]) == 1
    assert ops.ingest(s, "tenant", DEVICE, batch, auth=auth)["duplicates"] == 12


def test_batch_orders_by_utc_and_still_rejects_bad_timestamps(fleet):
    s, _, stress = fleet
    batch = stress._events("A", 0, 1)
    auth = {"device_sn": DEVICE, "tenant_id": "tenant"}
    batch[1]["received_at"] = []
    with pytest.raises(HTTPException) as exc:
        ops.ingest(s, "tenant", DEVICE, batch, auth=auth)
    assert exc.value.status_code == 422 and not ops.history(s, "tenant", DEVICE, 60)
    batch[1]["received_at"] = batch[1]["occurred_at"] = "2026-01-01T07:59:59+08:00"
    ops.ingest(s, "tenant", DEVICE, batch, auth=auth)
    rows = ops.history(s, "tenant", DEVICE, 60)
    assert rows[0]["occurred_at"] == "2025-12-31T23:59:59.000000+00:00"
    assert rows[1]["occurred_at"] == "2026-01-01T00:00:00.000000+00:00"


@pytest.mark.parametrize("component", ["", PART])
def test_cursor_page_includes_each_day_once_on_ties(fleet, component):
    s, _, _ = fleet
    s.add_all([sample("A"), sample("B"), sample("B", day=2), sample("C"),
               sample("D", tenant="other"), sample("E", device="fleet.live.A"),
               sample("F", stamp="1971-01-01T00:00:00.000000+00:00")])
    page = ops.history(s, "tenant", DEVICE, 3, component=component)
    assert [(r["event_id"], r["created_day"]) for r in page] == [("B", 2), ("C", 1), ("F", 1)]
    assert page[0] == dict(event_id="B", occurred_at=EPOCH, component_ref=PART,
                           metrics={}, created_day=2)
    before = json.dumps([EPOCH, "B", 2])
    older = ops.history(s, "tenant", DEVICE, 3, before=before, component=component)
    assert [(r["event_id"], r["created_day"]) for r in older] == [("A", 1), ("B", 1)]

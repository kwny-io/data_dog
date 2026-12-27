"""Connection diagnostics with synthetic events in an isolated database."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from data_dog.fleet_worker import low_state
from data_dog.service import runtime
from data_dog.service.fleet import Profile, device_key, register
from data_dog.service.routes import fleet_setup
from data_dog.storage.db import get_engine, session_scope
from data_dog.storage.models import FleetDevice, FleetNode, TelemetryEventRow

NOW = 1_800_000_000
KEY = device_key("simulation", "A")
PARTS = [
    f"joint_motor.{leg}_{axis}"
    for leg in ("front_left", "front_right", "rear_left", "rear_right")
    for axis in ("hip", "thigh", "knee")
]


def sample(part, *, age=1, arrival=0, key=KEY, tenant="pilot", **values):
    return TelemetryEventRow(
        tenant_id=tenant, device_sn=key, component_ref=part,
        occurred_at=datetime.fromtimestamp(NOW - age, timezone.utc).isoformat(),
        created_day=(NOW - arrival) // 86400, created_at=NOW - arrival,
        metrics={"_fleet_revision": 1, "_fleet_replayed": 0, "temperature": 40, **values},
    )


@pytest.fixture()
def diagnose(tmp_path, monkeypatch):
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'pilot.db').as_posix()}")
    monkeypatch.setenv("DD_DEVICE_SIGNING", "off")
    for model in (FleetDevice, FleetNode, TelemetryEventRow):
        model.__table__.create(get_engine())
    monkeypatch.setattr(fleet_setup, "time", SimpleNamespace(time=lambda: NOW))
    resolver = SimpleNamespace(resolve=lambda **kwargs: (True, None))
    monkeypatch.setattr(runtime, "_state", SimpleNamespace(resolver=resolver))

    def run(events, channel="http", **thresholds):
        profile = Profile(serial="A", source="simulation", enabled=True, channel=channel, **thresholds)
        with session_scope(tenant_id="pilot") as s:
            device = register(s, "pilot", profile)
            if channel == "dds":
                device.owner = "edge"
                device.lease_until = NOW + 30
                s.add(FleetNode(tenant_id="pilot", node_id="edge", heartbeat=NOW,
                                details={"dds": KEY, "devices": [KEY]}))
            for index, event in enumerate(events):
                event.event_id = str(index)
                s.add(event)
        return fleet_setup.connection(KEY, tenant="pilot")

    return run


def test_complete_window_counts_each_motor_once(diagnose):
    rows = [sample(p, current=0, torque=-2, age=60) for p in PARTS]
    report = diagnose([*rows, sample(PARTS[0])], current=10, torque=8)
    assert report["state"] == "receiving"
    assert report["coverage"] == {
        "source": "simulation", "historical": False, "covered": 12, "expected": 12,
        "missing": [], "missing_signals": {}, "complete": True,
    }


def test_missing_joint_is_separate_from_missing_signals(diagnose):
    rows = [sample(p, current=1, torque=0) for p in PARTS[:-2]]
    rows.extend([sample(PARTS[-2], current=False, torque=float("inf")),
                 sample(PARTS[-1], temperature=True), sample("joint_motor.unknown_hip")])
    result = diagnose(rows, current=10, torque=8)
    data = result["coverage"]
    assert data["covered"] == 11 and not data["complete"]
    assert data["missing"] == [PARTS[-1]]
    assert data["missing_signals"] == {"current": [PARTS[-2]], "torque": [PARTS[-2]]}
    assert {"关节映射", "关节覆盖", "电流缺测", "扭矩缺测"} <= {c["title"] for c in result["checks"]}


def test_old_replayed_skewed_and_foreign_readings_cannot_fill_live_window(diagnose):
    part = PARTS[0]
    report = diagnose([
        sample(part, age=61), sample(part, arrival=61), sample(part, age=-6),
        sample(part, arrival=-6), sample(part, _fleet_revision=2), sample(part, _fleet_replayed=1),
        sample(part, key=device_key("live", "A")), sample(part, tenant="other"),
    ])
    assert report["state"] == "waiting"
    assert report["coverage"]["covered"] == 0
    assert report["coverage"]["missing"] == PARTS
    assert report["coverage"]["missing_signals"] == {}


def test_file_reports_historical_legacy_positions_without_claiming_live_data(diagnose):
    legacy = [p.replace("_knee", "_calf").replace("_thigh", "_knee") for p in PARTS]
    report = diagnose([sample(p, age=3600, _fleet_replayed=1) for p in legacy], channel="file")
    assert report["state"] == "imported"
    data = report["coverage"]
    assert data["historical"] and data["complete"] and data["covered"] == 12


def test_bounded_sample_explains_gaps_even_within_the_freshness_window(diagnose):
    recent = [sample(PARTS[0]) for _ in range(180)]
    report = diagnose([*recent, sample(PARTS[3], age=10)])
    assert report["coverage"]["covered"] == 1
    assert any(c["title"] == "抽样范围" and "180" in c["message"] for c in report["checks"])


def test_ambiguous_knee_does_not_borrow_convention_from_other_time_or_leg(diagnose):
    report = diagnose([sample(PARTS[1], age=2), sample(PARTS[2]), sample(PARTS[4]),
                       sample(PARTS[8], _fleet_axes=2)])
    assert report["coverage"]["covered"] == 3
    assert PARTS[2] in report["coverage"]["missing"]
    assert PARTS[8] not in report["coverage"]["missing"]


@pytest.mark.parametrize("current", [None, 10])
def test_dds_does_not_estimate_current_from_torque(diagnose, current):
    profile = Profile(serial="A", source="simulation", channel="dds", current=current)
    preflight = fleet_setup.preflight(profile, tenant="pilot")
    motor = SimpleNamespace(temperature=40, tau_est=3, q=0)
    frame = SimpleNamespace(imu_state=SimpleNamespace(rpy=(0, 0, 0)), motor_state=[motor] * 12, tick=1)
    events = low_state(frame, profile.firmware, datetime.fromtimestamp(NOW - 1, timezone.utc).isoformat())
    rows = [sample(e["component_hint"], **json.loads(e["payload_inline"])) for e in events]
    report = diagnose(rows, channel="dds", current=current, torque=8)
    for result in (preflight, report):
        assert any("不能从扭矩推算" in c["message"] for c in result["checks"])
    assert report["state"] == "receiving"
    data = report["coverage"]
    assert data["covered"] == 12
    assert data["complete"] is (current is None)
    assert data["missing_signals"] == ({"current": PARTS} if current is not None else {})

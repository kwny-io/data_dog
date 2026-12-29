"""Exercise the publisher and subscriber without the SDK or network access."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from data_dog.fleet_worker import LowStateSource
from data_dog.go2_sim.dds_bridge import DdsTelemetryPublisher

CHANNEL = "unitree_sdk2py.core.channel"
TYPES = "unitree_sdk2py.idl.unitree_go.msg.dds_"


@pytest.fixture
def sdk(monkeypatch):
    # Distinct message types make swapped constructors observable.
    messages = SimpleNamespace(**{
        name: type(name, (SimpleNamespace,), {})
        for name in ("LowState_", "MotorState_", "IMUState_", "BmsState_")
    })
    channel = SimpleNamespace(ChannelFactoryInitialize=Mock(), ChannelPublisher=Mock(),
                              ChannelSubscriber=Mock())
    monkeypatch.setitem(sys.modules, CHANNEL, channel)
    monkeypatch.setitem(sys.modules, TYPES, messages)
    monkeypatch.setattr(LowStateSource, "_initialized", False)
    return channel, messages


@pytest.fixture
def telemetry():
    joints = [leg + "_" + axis for leg in ("FL", "FR", "RL", "RR")
              for axis in ("hip", "thigh", "calf")]
    return SimpleNamespace(
        joints=joints, q=list(range(12)), torque=[2.5] * 12, temperature=list(range(40, 52)),
        imu=None, battery=None, thermal=None,
        **{k: [0] * 12 for k in ("dq", "ddq", "q_raw", "dq_raw", "ddq_raw", "lost")},
    )


def test_published_frame_round_trips_through_subscriber(sdk, telemetry, monkeypatch):
    channel, messages = sdk
    monkeypatch.setenv("DD_FLEET_DOMAIN", "17")
    monkeypatch.setenv("DD_FLEET_INTERFACE", "test0")
    source = LowStateSource({"firmware": "3.2.1", "dds_condition": "stairs"})
    channel.ChannelFactoryInitialize.assert_called_once_with(17, "test0")
    channel.ChannelSubscriber.assert_called_once_with("rt/lowstate", messages.LowState_)
    callback, depth = channel.ChannelSubscriber.return_value.Init.call_args.args
    assert depth == 2
    publisher = DdsTelemetryPublisher(domain=17, interface="test0")
    channel.ChannelPublisher.assert_called_once_with("rt/lowstate", messages.LowState_)
    writer = channel.ChannelPublisher.return_value
    writer.Init.assert_called_once_with()
    writer.Write.side_effect = callback
    assert publisher.publish_telemetry(telemetry, tick=2**32)
    frame = writer.Write.call_args.args[0]
    assert isinstance(frame, messages.LowState_)
    assert isinstance(frame.imu_state, messages.IMUState_)
    assert isinstance(frame.bms_state, messages.BmsState_)
    assert len(frame.motor_state) == 20
    assert all(isinstance(m, messages.MotorState_) for m in frame.motor_state)
    assert frame.tick == 2**32 - 1

    events = [msg.payload for msg in source.poll(0)]
    assert len(events) == 12
    by_joint = {e["component_hint"]: json.loads(e["payload_inline"]) for e in events}
    knee = by_joint["joint_motor.front_left_knee"]
    assert (knee["q"], knee["temperature"], knee["torque"]) == (2, 42, 2.5)
    assert by_joint["joint_motor.rear_right_hip"]["q"] == 9
    assert all(v["operating_condition"] == "stairs" and "current" not in v
               for v in by_joint.values())
    assert publisher.state()["published"] == 1
    source.close()
    channel.ChannelSubscriber.return_value.Close.assert_called_once_with()
    publisher.close()
    assert not publisher.state()["connected"]
    assert not publisher.publish_telemetry(telemetry)
    assert writer.Write.call_count == 1


def test_missing_sdk_and_disabled_output_are_distinguishable(monkeypatch):
    monkeypatch.setitem(sys.modules, CHANNEL, None)
    disabled = DdsTelemetryPublisher(enabled=False)
    assert not disabled.state()["enabled"] and disabled.state()["last_error"] == "已关闭"
    missing = DdsTelemetryPublisher()
    assert not missing.state()["connected"]
    assert "data-dog[dds]" in missing.state()["last_error"]
    assert not missing.publish_telemetry(None)
    assert missing.state()["published"] == 0


@pytest.mark.parametrize("factory", [True, False])
def test_initialization_failure_cannot_use_a_partial_writer(sdk, telemetry, factory):
    channel, _ = sdk
    writer = channel.ChannelPublisher.return_value
    init = channel.ChannelFactoryInitialize if factory else writer.Init
    init.side_effect = OSError("test failure")
    publisher = DdsTelemetryPublisher()
    assert not publisher.state()["connected"]
    assert "OSError: test failure" in publisher.state()["last_error"]
    assert not publisher.publish_telemetry(telemetry)
    writer.Write.assert_not_called()


def test_write_failure_does_not_count_as_success_or_disable_retry(sdk, telemetry):
    channel, _ = sdk
    channel.ChannelPublisher.return_value.Write.side_effect = [OSError("offline"), None]
    publisher = DdsTelemetryPublisher()
    assert not publisher.publish_telemetry(telemetry)
    assert "offline" in publisher.state()["last_error"]
    assert publisher.state()["published"] == 0
    assert publisher.publish_telemetry(telemetry)
    assert publisher.state()["published"] == publisher.state()["failed"] == 1

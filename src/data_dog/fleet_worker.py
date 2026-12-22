"""Run a tenant-scoped passive collector: python -m data_dog.fleet_worker --tenant site."""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from .go2_sim.dds_bridge import _SLOT_OF_JOINT
from .service.fleet import claim, describe, heartbeat, ingest
from .storage.db import session_scope
from .storage.models import FleetDevice
from .stream.base import QueueSource, StreamMessage

LOG = logging.getLogger("data_dog.fleet_worker")
_LEGS = {"FL": "front_left", "FR": "front_right", "RL": "rear_left", "RR": "rear_right"}


def low_state(frame: Any, firmware: str, stamp: str, *, sequence: int = 0) -> list[dict[str, Any]]:
    """Normalize one read-only LowState frame. Never synthesize motor current."""
    roll, pitch, yaw = frame.imu_state.rpy
    events = []
    for name, slot in _SLOT_OF_JOINT.items():
        leg, axis = name.split("_")
        motor = frame.motor_state[slot]
        component = _LEGS[leg] + "_" + ("knee" if axis == "calf" else axis)
        values = {"temperature": float(motor.temperature), "torque": float(motor.tau_est),
                  "q": float(motor.q), "roll": float(roll), "pitch": float(pitch), "yaw": float(yaw)}
        events.append({"event_id": f"{stamp}-{frame.tick}-{slot}", "occurred_at": stamp,
                       "received_at": stamp, "sequence": sequence, "vendor": "unitree",
                       "model": "go2", "firmware": firmware, "protocol_version": "motor-log-v2",
                       "component_hint": "joint_motor." + component,
                       "payload_inline": json.dumps(values, allow_nan=False)})
    return events


class LowStateSource(QueueSource):
    _initialized = False

    def __init__(self, config: dict):
        super().__init__(maxsize=1200)
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import LowState_
        if not LowStateSource._initialized:
            ChannelFactoryInitialize(int(os.getenv("DD_FLEET_DOMAIN", "0")),
                                     os.getenv("DD_FLEET_INTERFACE") or None)
            LowStateSource._initialized = True
        self.last = float("-inf")
        self.sequence = 0
        self.firmware = config["firmware"]
        self.sub = ChannelSubscriber("rt/lowstate", LowState_)
        self.sub.Init(self.receive, 2)

    def receive(self, frame: Any) -> None:
        now = time.monotonic()
        if now - self.last < .2:
            return
        self.last = now
        # The device tick advances even on deliberately skipped frames. Keep it in
        # the event ID, but measure coverage over selected frames per joint.
        self.sequence += 1
        try:
            stamp = datetime.now(timezone.utc).isoformat()
            for event in low_state(frame, self.firmware, stamp, sequence=self.sequence):
                self.push(StreamMessage(event, None))
        except (ValueError, TypeError, IndexError, AttributeError, OverflowError):
            self.dropped += len(_SLOT_OF_JOINT)

    def close(self) -> None:
        super().close()
        self.sub.Close()


class Collector:
    def __init__(self, tenant: str, node: str):
        self.tenant = tenant
        self.node = node
        self.sources: dict[str, tuple[int, QueueSource]] = {}
        self.errors: dict[str, str] = {}
        self.accepted = 0
        self.rejected = 0
        self.dropped = 0
        self.dds = os.getenv("DD_FLEET_DDS_DEVICE", "")
        self.mqtt = os.getenv("DD_STREAM_MQTT_URL", "")
        self.prefix = os.getenv("DD_FLEET_MQTT_PREFIX", "")
        self.capacity = max(1, int(os.getenv("DD_FLEET_CAPACITY", "24")))

    def open(self, spec: dict[str, Any]) -> QueueSource:
        if spec["channel"] == "dds":
            return LowStateSource(spec)
        from .stream.bus import MqttSource
        return MqttSource(url=self.mqtt, topic=spec["topic"], tenant_id=self.tenant,
                          device_sn=spec["id"], maxsize=1200)

    def drop(self, key: str) -> None:
        entry = self.sources.pop(key, None)
        if entry:
            source = entry[1]
            try:
                source.close()
            except Exception as exc:
                self.errors[key] = type(exc).__name__
            finally:
                self.dropped += source.dropped

    def release(self, key: str, revision: int) -> None:
        with session_scope(tenant_id=self.tenant) as s:
            s.query(FleetDevice).filter_by(
                tenant_id=self.tenant, device_id=key, owner=self.node, revision=revision
            ).update({"owner": "", "lease_until": 0})

    def status(self) -> dict[str, Any]:
        return {
            "devices": list(self.sources), "errors": dict(self.errors),
            "accepted": self.accepted, "rejected": self.rejected,
            "capacity": self.capacity, "mqtt": bool(self.mqtt and self.prefix),
            "dds": self.dds, "dropped": self.dropped + sum(
                src.dropped for _, src in self.sources.values()),
        }

    def sync(self) -> None:
        now = time.time()
        owned: dict[str, dict] = {}
        with session_scope(tenant_id=self.tenant) as s:
            devices = (s.query(FleetDevice).filter_by(tenant_id=self.tenant, enabled=1)
                       .filter(FleetDevice.channel.in_(["mqtt", "dds"]))
                       .order_by((FleetDevice.owner == self.node).desc(), FleetDevice.device_id))
            for row in devices:
                if len(owned) >= self.capacity:
                    break
                if row.channel == "dds" and row.device_id != self.dds:
                    continue
                if row.channel == "mqtt" and (not self.mqtt or not self.prefix or
                                              not row.config["topic"].startswith(self.prefix)):
                    continue
                if claim(s, self.tenant, row.device_id, self.node, row.revision, now):
                    owned[row.device_id] = describe(row)
        for key in self.errors.keys() - owned.keys():
            self.errors.pop(key)
        for key in list(self.sources):
            if key not in owned or self.sources[key][0] != owned[key]["revision"]:
                self.drop(key)
        for key, spec in owned.items():
            if key in self.sources:
                continue
            try:
                self.sources[key] = spec["revision"], self.open(spec)
                self.errors.pop(key, None)
            except Exception as exc:
                self.errors[key] = type(exc).__name__
                # Release immediately so a compatible standby can take over.
                self.release(key, spec["revision"])
        with session_scope(tenant_id=self.tenant) as s:
            heartbeat(s, self.tenant, self.node, self.status())

    def consume(self) -> None:
        for key, (revision, source) in list(self.sources.items()):
            try:
                messages = source.poll(0)
            except Exception as exc:
                self.drop(key)
                self.errors[key] = type(exc).__name__
                try:
                    self.release(key, revision)
                except Exception:
                    LOG.exception("无法主动释放采集租约，等待自然过期")
                continue
            for i in range(0, len(messages), 120):
                batch = [m.payload for m in messages[i:i + 120]]
                try:
                    with session_scope(tenant_id=self.tenant) as s:
                        result = ingest(s, self.tenant, key, batch, revision=revision, node=self.node,
                                        auth={"tenant_id": self.tenant, "device_sn": key,
                                              "principal": "fleet-collector"})
                    self.accepted += result["accepted"]
                    self.errors.pop(key, None)
                except Exception as exc:
                    self.rejected += len(batch)
                    self.errors[key] = type(exc).__name__

    def run(self) -> None:
        next_sync = 0.0
        try:
            while True:
                if time.monotonic() >= next_sync:
                    try:
                        self.sync()
                    except Exception:
                        LOG.exception("节点同步失败，暂停采集")
                        time.sleep(3)
                        continue
                    next_sync = time.monotonic() + 5
                self.consume()
                time.sleep(.25)
        finally:
            for key in list(self.sources):
                self.drop(key)
            with session_scope(tenant_id=self.tenant) as s:
                s.query(FleetDevice).filter_by(tenant_id=self.tenant, owner=self.node).update(
                    {"owner": "", "lease_until": 0})
                heartbeat(s, self.tenant, self.node, {**self.status(), "stopped": True})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    args = parser.parse_args()
    name = socket.gethostname()[:72] + "-" + uuid.uuid4().hex[:12]
    Collector(args.tenant, name).run()


if __name__ == "__main__":
    main()

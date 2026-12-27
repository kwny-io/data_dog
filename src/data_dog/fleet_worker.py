"""Run a tenant-scoped passive collector: python -m data_dog.fleet_worker --tenant site."""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from .fleet.operations import claim, describe, heartbeat, ingest
from .fleet_handoff import Handoff
from .fleet_mirror import FleetMirror
from .fleet_release import release_info
from .fleet_spool import FleetSpool, Pending
from .go2_sim.dds_bridge import _SLOT_OF_JOINT
from .storage.db import session_scope
from .storage.models import FleetDevice
from .stream.base import QueueSource, StreamMessage

LOG = logging.getLogger("data_dog.fleet_worker")
_LEGS = {"FL": "front_left", "FR": "front_right", "RL": "rear_left", "RR": "rear_right"}


def low_state(frame: Any, firmware: str, stamp: str, *, sequence: int = 0,
              condition: str = "") -> list[dict[str, Any]]:
    """Normalize one read-only LowState frame. Never synthesize motor current."""
    roll, pitch, yaw = frame.imu_state.rpy
    events = []
    for name, slot in _SLOT_OF_JOINT.items():
        leg, axis = name.split("_")
        motor = frame.motor_state[slot]
        component = _LEGS[leg] + "_" + ("knee" if axis == "calf" else axis)
        values: dict[str, Any] = {"temperature": float(motor.temperature), "torque": float(motor.tau_est),
                  "q": float(motor.q), "roll": float(roll), "pitch": float(pitch), "yaw": float(yaw)}
        if condition:
            values["operating_condition"] = condition
        events.append({"event_id": f"{stamp}-{frame.tick}-{slot}", "occurred_at": stamp,
                       "received_at": stamp, "sequence": sequence, "vendor": "unitree",
                       "model": "go2", "firmware": firmware, "protocol_version": "motor-log-v2",
                       "component_hint": "joint_motor." + component,
                       "payload_inline": json.dumps(values, allow_nan=False)})
    return events


class LowStateSource(QueueSource):
    _initialized = False
    condition = ""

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
        self.condition = config.get("dds_condition", "")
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
            for event in low_state(frame, self.firmware, stamp, sequence=self.sequence,
                                   condition=self.condition):
                self.push(StreamMessage(event, None))
        except (ValueError, TypeError, IndexError, AttributeError, OverflowError):
            self.dropped += len(_SLOT_OF_JOINT)

    def close(self) -> None:
        super().close()
        self.sub.Close()


def _diagnostics(prefix: str) -> dict[str, Any]:
    """Only inspect local interface names and package metadata, not network peers."""
    try:
        interfaces = sorted(name for _, name in socket.if_nameindex())
    except (AttributeError, OSError):
        interfaces = []

    def available(package: str) -> bool:
        try:
            return importlib.util.find_spec(package) is not None
        except (ImportError, ValueError, AttributeError):
            return False

    try:
        domain = int(os.getenv("DD_FLEET_DOMAIN", "0"))
    except ValueError:
        domain = -1
    return {"interfaces": interfaces, "interface": os.getenv("DD_FLEET_INTERFACE", ""),
            "domain": domain, "sdk": available("unitree_sdk2py"),
            "mqtt_driver": available("paho.mqtt.client"), "mqtt_prefix": prefix}


class Collector:
    def __init__(self, tenant: str, node: str, *, spool_id: str | None = None):
        self.tenant = tenant
        self.node = node
        self.spool_id = spool_id or node
        self.spool = FleetSpool(tenant, self.spool_id)
        self.handoff = Handoff(self.spool, node)
        self.mirror = FleetMirror(self.spool)
        self.waiting_for_lease: list[str] = []
        self._capture_lock = threading.Lock()
        self._poll_failures: dict[str, str] = {}
        self._disk_errors: dict[str, str] = {}
        self._batch_limit: dict[str, int] = {}
        self._stop = threading.Event()
        self.duplicates = 0
        self.replayed = 0
        self.sources: dict[str, tuple[int, QueueSource]] = {}
        self.errors: dict[str, str] = {}
        self.accepted = 0
        self.rejected = 0
        self.dropped = 0
        self.dds = os.getenv("DD_FLEET_DDS_DEVICE", "")
        self.mqtt = os.getenv("DD_STREAM_MQTT_URL", "")
        self.prefix = os.getenv("DD_FLEET_MQTT_PREFIX", "")
        self.diagnostics = _diagnostics(self.prefix)
        self.capacity = max(1, int(os.getenv("DD_FLEET_CAPACITY", "24")))

    def open(self, spec: dict[str, Any]) -> QueueSource:
        if spec["channel"] == "dds":
            return LowStateSource(spec)
        from .stream.bus import MqttSource
        return MqttSource(url=self.mqtt, topic=spec["topic"], tenant_id=self.tenant,
                          device_sn=spec["id"], maxsize=1200)

    def drop(self, key: str) -> None:
        with self._capture_lock:
            entry = self.sources.pop(key, None)
            self._poll_failures.pop(key, None)
            self._batch_limit.pop(key, None)
        if entry:
            source = entry[1]
            try:
                source.close()
            except Exception as exc:
                self.errors[key] = type(exc).__name__
            finally:
                # QueueSource retains buffered messages when closed.
                self._store(key, entry[0], source)
                self.dropped += source.dropped

    def release(self, key: str, revision: int) -> None:
        with session_scope(tenant_id=self.tenant) as s:
            s.query(FleetDevice).filter_by(
                tenant_id=self.tenant, device_id=key, owner=self.node, revision=revision
            ).update({"owner": "", "lease_until": 0})

    def status(self) -> dict[str, Any]:
        stats = self.spool.status()
        with self._capture_lock:
            return {
                **release_info(), "handoff": self.handoff.status(), "mirror": self.mirror.status(),
                **stats, "spool_id": self.spool_id, "diagnostics": self.diagnostics,
                "waiting_for_lease": list(self.waiting_for_lease),
                "devices": list(self.sources), "errors": {**self.errors, **self._disk_errors},
                "accepted": self.accepted, "rejected": self.rejected,
                "replayed": self.replayed, "duplicates": self.duplicates,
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
        self.handoff.sync(owned)
        for key in self.errors.keys() - owned.keys():
            self.errors.pop(key)
        for key in list(self.sources):
            if key not in owned or self.sources[key][0] != owned[key]["revision"]:
                self.drop(key)
        for key, spec in owned.items():
            if key in self.sources:
                continue
            try:
                source = self.open(spec)
                with self._capture_lock:
                    self.sources[key] = spec["revision"], source
                self.errors.pop(key, None)
            except Exception as exc:
                # A recovered central store can accept previous records even
                # while the source broker remains unavailable.
                try:
                    backlog = self.spool.head(key, spec["revision"],
                                              self._batch_limit.get(key, 48))
                    if backlog:
                        self._deliver(key, spec["revision"], backlog)
                finally:
                    self.errors[key] = type(exc).__name__
                    self.release(key, spec["revision"])
        # Examine versions only after a successful registry read. A different
        # current owner alone is not grounds to discard this node's queue.
        queued = self.spool.pending_devices()
        waiting = set()
        with session_scope(tenant_id=self.tenant) as s:
            for key, revision in queued:
                if key in owned and owned[key]["revision"] == revision:
                    continue
                device = s.get(FleetDevice, (self.tenant, key))
                if device is not None and device.revision != revision:
                    self.rejected += self.spool.quarantine_stale(key, revision)
                elif key not in self.sources:
                    waiting.add(key)
            self.waiting_for_lease = sorted(waiting)
            heartbeat(s, self.tenant, self.node, self.status())

    def _store(self, key: str, revision: int, source: QueueSource) -> None:
        try:
            messages = source.poll(0)
        except Exception as exc:
            if key in self.sources:
                self._poll_failures[key] = type(exc).__name__
            return
        if not messages:
            return
        try:
            lost = self.spool.append(key, revision, [m.payload for m in messages])
        except (sqlite3.Error, OSError) as exc:
            self.dropped += len(messages)
            self._disk_errors[key] = type(exc).__name__
            return
        if lost:
            self.dropped += lost
            self._disk_errors[key] = "SpoolFullOrInvalidPayload"
        else:
            self._disk_errors.pop(key, None)

    def _capture(self) -> None:
        with self._capture_lock:
            for key, (revision, source) in self.sources.items():
                if key not in self._poll_failures:
                    self._store(key, revision, source)

    def _capture_loop(self) -> None:
        # Never block local draining on central DB timeouts, heartbeat or retries.
        while not self._stop.wait(.2):
            self._capture()

    def _deliver(self, key: str, revision: int, pending: Pending) -> None:
        try:
            with session_scope(tenant_id=self.tenant) as s:
                result = ingest(
                    s, self.tenant, key, pending.events, revision=revision,
                    node=self.node, replayed=pending.replayed,
                    auth={"tenant_id": self.tenant, "device_sn": key,
                          "principal": "fleet-collector"})
        except HTTPException as exc:
            self.errors[key] = f"HTTP_{exc.status_code}"
            if exc.status_code == 422:
                # Split bad input without sacrificing good neighbours. A single
                # rejection can also mean a transient gateway limit, so retry.
                if len(pending.ids) > 1:
                    self._batch_limit[key] = min(self._batch_limit.get(key, 48),
                                                 len(pending.ids) // 2)
                    return
                if pending.attempts >= 3:
                    self.spool.defer(pending, "invalid_event")
                    self.rejected += 1
                    self._batch_limit.pop(key, None)
                    return
            self.spool.defer(pending)
            return
        except Exception as exc:
            self.spool.defer(pending)
            self.errors[key] = type(exc).__name__
            return
        # Session commit completed. A crash before this deletion only causes a
        # duplicate retry using the same tenant, device and original event IDs.
        self.spool.ack(pending)
        self.accepted += result["accepted"]
        self.duplicates += result.get("duplicates", 0)
        if pending.replayed:
            self.replayed += result["accepted"]
            self._batch_limit.pop(key, None)
        self.errors.pop(key, None)

    def consume(self, *, online: bool = True) -> None:
        self._capture()
        previous, latest = self.spool.turn()
        for key, (revision, _) in list(self.sources.items()):
            with self._capture_lock:
                failure = self._poll_failures.pop(key, "")
            if failure:
                self.drop(key)
                self.errors[key] = failure
                if online:
                    try:
                        self.release(key, revision)
                    except Exception as exc:
                        LOG.warning("租约释放失败，等待自然过期 (%s)", type(exc).__name__)
                continue
            if not online:
                continue
            # Give current telemetry priority, even when the oldest sample is in
            # backoff. Bound total traffic to 48 samples per device per upload turn.
            replay_limit = self._batch_limit.get(key, 48)
            backlog = self.spool.head(key, revision, replay_limit, through=previous)
            # Reserve a frame's worth of capacity for outstanding retries.
            live = self.spool.head(key, revision, 36 if backlog else 48, after=previous,
                                   through=latest, live=True)
            budget = 48
            if live:
                self._deliver(key, revision, live)
                budget -= len(live.ids)
            if backlog:
                if len(backlog.ids) > budget:
                    backlog = self.spool.head(key, revision, budget, through=previous)
                if backlog:
                    self._deliver(key, revision, backlog)

    def run(self) -> None:
        next_sync = 0.0
        online = False
        capture = threading.Thread(target=self._capture_loop, name="fleet-spool", daemon=True)
        capture.start()
        mirror = None
        if self.mirror.root:
            mirror = threading.Thread(target=self.mirror.run, args=(self._stop,),
                                      name="fleet-mirror", daemon=True)
            mirror.start()
        try:
            while True:
                if time.monotonic() >= next_sync:
                    try:
                        self.sync()
                        if not online:
                            # Include anything captured during a disconnected sync
                            # in the replay range, never in the live heartbeat.
                            self.spool.turn()
                        online = True
                    except Exception as exc:
                        online = False
                        LOG.warning("节点同步失败，继续本地缓存 (%s)", type(exc).__name__)
                    next_sync = time.monotonic() + 5
                try:
                    self.consume(online=online)
                except (sqlite3.Error, OSError) as exc:
                    LOG.warning("本地队列读写失败 (%s)", type(exc).__name__)
                time.sleep(.25)
        finally:
            self._stop.set()
            capture.join()
            if mirror:
                mirror.join(timeout=2)
            for key in list(self.sources):
                self.drop(key)
            try:
                with session_scope(tenant_id=self.tenant) as s:
                    s.query(FleetDevice).filter_by(tenant_id=self.tenant, owner=self.node).update(
                        {"owner": "", "lease_until": 0})
                    heartbeat(s, self.tenant, self.node, {**self.status(), "stopped": True})
            except Exception as exc:
                LOG.warning("停机心跳失败 (%s)", type(exc).__name__)
            finally:
                self.spool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    args = parser.parse_args()
    stable = os.getenv("DD_FLEET_NODE_ID", "").strip() or socket.gethostname()
    name = stable[:72] + "-" + uuid.uuid4().hex[:12]
    Collector(args.tenant, name, spool_id=stable).run()


if __name__ == "__main__":
    main()

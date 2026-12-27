"""Single MQTT collector. The shared fleet worker still owns leases and the spool."""

import os
import re
import signal
import sys
import threading
import time
import uuid
from pathlib import Path

from data_dog.fleet_worker import Collector
from data_dog.storage.db import session_scope
from data_dog.storage.models import FleetNode
from data_dog.stream.bus import MqttSource

NODE_FILE = Path("/tmp/pilot-node")


def mqtt_endpoint() -> str:
    # Do not silently downgrade to the shared worker's plain TCP defaults.
    for name in (
        "PILOT_MQTT_HOST",
        "PILOT_MQTT_USER",
        "PILOT_MQTT_PASSWORD",
        "DD_FLEET_MQTT_PREFIX",
    ):
        if not os.environ.get(name, "").strip():
            raise ValueError(f"mqtt profile requires {name}")
    host = os.environ["PILOT_MQTT_HOST"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise ValueError("PILOT_MQTT_HOST must be a bare host name")
    prefix = os.environ["DD_FLEET_MQTT_PREFIX"]
    if not prefix.endswith("/") or prefix == "/" or any(c in prefix for c in "+#"):
        raise ValueError("Use a site-specific MQTT prefix ending in / without wildcards")
    return f"mqtts://{host}:8883"


class PilotSource(MqttSource):
    def __init__(self, url: str, tenant: str, topic: str, device: str):
        import paho.mqtt.client as mqtt

        self.subscribed = threading.Event()
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client.username_pw_set(os.environ["PILOT_MQTT_USER"], os.environ["PILOT_MQTT_PASSWORD"])
        client.tls_set()
        # MqttSource subscribes on initial connect. Restore that subscription
        # after reconnect because the default Paho session is clean.
        first = True

        def connected(client, userdata, flags, reason_code, properties):
            nonlocal first
            if not first and not reason_code.is_failure:
                client.subscribe(topic, qos=1)
            first = False

        def subscribed(client, userdata, mid, codes, properties):
            if codes and all(not code.is_failure for code in codes):
                self.subscribed.set()
            else:
                self.subscribed.clear()

        client.on_connect = connected
        client.on_subscribe = subscribed
        client.on_disconnect = lambda *_: self.subscribed.clear()
        super().__init__(
            url=url, topic=topic, tenant_id=tenant, device_sn=device, client=client, maxsize=1200
        )


class PilotCollector(Collector):
    def open(self, spec: dict) -> PilotSource:
        if spec["channel"] != "mqtt" or not spec["topic"].startswith(self.prefix):
            raise ValueError("Outside the pilot MQTT subscription scope")
        return PilotSource(self.mqtt, self.tenant, spec["topic"], spec["id"])

    def status(self) -> dict:
        result = super().status()
        with self._capture_lock:
            for key, (_, source) in self.sources.items():
                if not source.subscribed.is_set():
                    result["errors"][key] = "MQTT subscription unavailable"
        return result


def healthy(tenant: str) -> bool:
    # Check this process incarnation only, even when the stable spool ID is reused.
    node = NODE_FILE.read_text(encoding="utf-8")
    with session_scope(tenant_id=tenant) as session:
        row = session.get(FleetNode, (tenant, node))
        return bool(
            row
            and row.heartbeat > time.time() - 30
            and row.details.get("mqtt")
            and not row.details.get("stopped")
            and not row.details.get("errors")
        )


def main() -> None:
    tenant = os.environ["PILOT_TENANT"]
    if sys.argv[1:] == ["health"]:
        raise SystemExit(0 if healthy(tenant) else 1)
    os.environ["DD_STREAM_MQTT_URL"] = mqtt_endpoint()
    stable = os.environ["DD_FLEET_NODE_ID"]
    node = stable[:72] + "-" + uuid.uuid4().hex[:12]
    worker = PilotCollector(tenant, node, spool_id=stable)
    NODE_FILE.write_text(node, encoding="utf-8")
    # Allow Collector.run's finally block to release leases and close SQLite.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        worker.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

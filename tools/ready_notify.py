"""Exercise the two IM robot protocols against loopback only, in a fresh CLI process."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

_ROBOTS = {
    "wecom": ("qyapi.weixin.qq.com", "/cgi-bin/webhook/send?key=local-probe"),
    "dingtalk": ("oapi.dingtalk.com", "/robot/send?access_token=local-probe"),
}


@contextmanager
def _receiver(path):
    """Reject attempt one, accept the retry and escalation, then stall a separate probe."""
    received = []
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not log URLs, even for a test robot.

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != path or not 0 < size <= 65536:
                self.send_error(400)
                return
            received.append((self.headers.get_content_type(), json.loads(self.rfile.read(size))))
            if len(received) == 4:
                release.wait(3)
                return
            error = 310000 if len(received) == 1 else 0
            body = json.dumps({"errcode": error, "errmsg": "private-test-response"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}", received
        finally:
            release.set()
            server.shutdown()
            thread.join()


def _exercise(provider, received):
    from data_dog.alerting.escalation import EscalationEngine
    from data_dog.alerting.lifecycle import AlertEvent
    from data_dog.alerting.notifiers import IMNotifier, Notification, Route
    from data_dog.alerting.oncall import make_rota_id
    from data_dog.storage import repository as repo
    from data_dog.storage.db import session_scope

    tenant = f"local-{provider}"
    event_id = f"test-{provider}"
    now = 1000
    engine = EscalationEngine(clock=lambda: now)
    with session_scope(tenant_id=tenant) as session:
        for level in (1, 2, 3):
            repo.upsert_rota(
                session, tenant_id=tenant, rota_id=make_rota_id("joint_motor", level, 900),
                domain="joint_motor", level=level, assignee=f"test-{level}",
                start_at=900, end_at=2000, channel="im",
            )
        repo.save_alert(session, AlertEvent(
            event_id=event_id, idempotency_key=event_id, state="confirmed",
            component_ref="joint_motor.front_knee", device_ref="simulation",
            event_type="overheat", severity="critical", summary="离线测试",
        ), tenant_id=tenant)
        alert = repo.get_alert(session, event_id, tenant_id=tenant)

    def ledger():
        with session_scope(tenant_id=tenant) as session:
            rows = repo.list_deliveries(session, tenant_id=tenant)
            return sorted(rows, key=lambda r: r["level"])

    first = engine.dispatch(tenant_id=tenant, alert=alert)
    failed, = ledger()
    now += 4
    retry = engine.dispatch(tenant_id=tenant, alert=alert)
    retried, = ledger()
    now += 9
    early = engine.sweep_once()
    now += 1
    due = engine.sweep_once()
    replay = engine.sweep_once()
    ack = engine.ack(tenant_id=tenant, event_id=event_id)
    repeated = engine.ack(tenant_id=tenant, event_id=event_id)
    now += 100
    later = engine.sweep_once()
    one, two = ledger()
    dispatch_count = len(received)

    # An ambiguous transport outcome must not be counted as a platform success.
    os.environ["DD_NOTIFY_HTTP_TIMEOUT_S"] = "0.2"
    timeout = IMNotifier().send(Notification("stall", "测试", "超时"), route=Route("im", ""))
    checks = {
        "business_rejection": not first.ok and first.reason == f"{provider}: business_error"
        and failed["last_error"] == first.reason and failed["attempts"] == 1,
        "explicit_retry": retry.ok and first.delivery_id == retry.delivery_id
        and retried["attempts"] == 2 and not retried["last_error"],
        "escalation_once": early["scanned"] == 0 and due["escalated"] == 1
        and replay["scanned"] == 0 and one["status"] == "escalated"
        and two["level"] == 2 and two["attempts"] == 1 and not two["last_error"],
        "ack_stops_escalation": ack == 1 and repeated == later["scanned"] == 0
        and two["status"] == "acked" and dispatch_count == 3,
        "robot_text": len(received) == 4 and all(
            mime == "application/json" and body.get("msgtype") == "text"
            and event_id in body["text"]["content"] and "离线测试" in body["text"]["content"]
            for mime, body in received[:3]),
        "timeout_unconfirmed": not timeout.ok and timeout.detail == "im_transport_error"
        and not timeout.receipt and len(received) == 4,
        "no_secrets_in_ledger": all(
            not row["target"] and "local-probe" not in str(row)
            and "private-test-response" not in str(row) for row in (failed, retried, one, two)
        ),
    }
    return dict(ok=all(checks.values()), checks=checks, http_requests=len(received),
                delivery_attempts=[one["attempts"], two["attempts"]])


@contextmanager
def _isolated_settings(**values):
    # Restore only the modified keys. Clearing os.environ can lose empty Git variables.
    saved = {key: os.environ.get(key) for key in values}
    try:
        os.environ.update(values)
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def _run(provider, directory):
    from data_dog.alerting import notifiers
    from data_dog.storage import db

    host, path = _ROBOTS[provider]
    url = f"sqlite:///{(directory / (provider + '.sqlite')).as_posix()}"
    with _receiver(path) as (target, received):
        # Alias only the loopback IP to the existing robot protocol. Neither a public
        # hostname nor a user-supplied target is used to build any request.
        with _isolated_settings(
            DD_DATABASE_URL=url, DD_NOTIFY_ENABLED="0", DD_IM_WEBHOOK_URL=target,
            DD_NOTIFY_ALLOW_PRIVATE="1", DD_NOTIFY_HTTP_TIMEOUT_S="5",
            DD_NOTIFY_MAX_LEVEL="3", DD_NOTIFY_ACK_SLA_S="10", DD_NOTIFY_SLA_L2_S="20",
        ), patch.dict(notifiers._IM_ROBOTS, {"127.0.0.1": notifiers._IM_ROBOTS[host]}):
            db.reset_engine()
            try:
                # Use the same cached engine as dispatch so reset_engine closes
                # all Windows file handles before the temporary directory exits.
                db.init_db()
                return _exercise(provider, received)
            finally:
                db.reset_engine()


def main(argv):
    if argv not in ([], ["--json"]):
        print(json.dumps({"ok": False, "error": "only --json is supported"}))
        return 2
    report = {"mode": "loopback", "external_delivery_verified": False}
    try:
        with tempfile.TemporaryDirectory(prefix="dd-notify-") as folder:
            results = {provider: _run(provider, Path(folder)) for provider in _ROBOTS}
            report.update(ok=all(r["ok"] for r in results.values()), providers=results)
    except Exception:
        report.update(ok=False, error="local_drill_failed")
    print(json.dumps(report, indent=None if argv else 2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    raise SystemExit(main(sys.argv[1:]))

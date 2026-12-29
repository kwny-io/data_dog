"""Run the IM drill with real local sockets, blocking every non-loopback destination."""

import json
import os
import socket
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def drill(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import ready_notify

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{(tmp_path / 'unused.sqlite').as_posix()}")
    monkeypatch.setenv("DD_NOTIFY_ENABLED", "1")
    monkeypatch.setenv("DD_NOTIFY_HTTP_TIMEOUT_S", "65")
    monkeypatch.setenv("DD_NOTIFY_ALLOW_PRIVATE", "0")
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", "https://private.invalid/hook?key=unused-secret")
    connect, resolve = socket.socket.connect, socket.getaddrinfo
    calls = []

    def local_connect(sock, address):
        if address[0] != "127.0.0.1":
            pytest.fail("unexpected non-local notification")
        calls.append(address)
        return connect(sock, address)

    def local_resolve(host, *args, **kw):
        if host != "127.0.0.1":
            pytest.fail("unexpected robot DNS lookup")
        return resolve(host, *args, **kw)

    monkeypatch.setattr(socket.socket, "connect", local_connect)
    monkeypatch.setattr(socket, "getaddrinfo", local_resolve)
    before = {k: v for k, v in os.environ.items() if k.startswith("DD_")}
    yield ready_notify, calls
    assert before == {k: v for k, v in os.environ.items() if k.startswith("DD_")}
    assert not list(tmp_path.iterdir())


def _report(capsys):
    out, err = capsys.readouterr()
    assert not err
    for private in ("unused-secret", "private.invalid", "local-probe", "private-test-response"):
        assert private not in out
    return json.loads(out)


def test_real_loopback_http_and_isolated_delivery_ledger(drill, capsys):
    tool, calls = drill
    assert tool.main(["--json"]) == 0
    report = _report(capsys)
    assert report["mode"] == "loopback" and report["ok"] is True
    assert report["external_delivery_verified"] is False
    assert set(report["providers"]) == {"wecom", "dingtalk"}
    assert len(calls) == 8
    for row in report["providers"].values():
        assert row["http_requests"] == 4
        assert row["delivery_attempts"] == [2, 1]
        assert row["checks"] == dict.fromkeys((
            "business_rejection", "explicit_retry", "escalation_once", "ack_stops_escalation",
            "robot_text", "timeout_unconfirmed", "no_secrets_in_ledger",
        ), True)


def test_no_destination_override_or_live_mode(drill, capsys):
    tool, calls = drill
    assert tool.main(["--url", "https://private.invalid/unused-secret"]) == 2
    assert not _report(capsys)["ok"]
    assert not calls


def test_receiver_cleanup_and_redaction_on_failure(drill, capsys, monkeypatch):
    tool, calls = drill

    def fail(*args):
        raise RuntimeError("unused-secret")

    monkeypatch.setattr(tool, "_exercise", fail)
    assert tool.main([]) == 1
    assert _report(capsys)["error"] == "local_drill_failed"
    assert not calls

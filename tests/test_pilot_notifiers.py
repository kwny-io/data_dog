"""IM 通知离线验收。保留 URL 安全检查，替换 DNS 和实际传输。"""
import json
from unittest.mock import Mock

import pytest

from data_dog.alerting import notifiers
from data_dog.alerting.notifiers import DeliveryResult, Notification, NotifierRegistry, Route
from data_dog.data_plane import fetch

WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo-secret"
DINGTALK = "https://oapi.dingtalk.com/robot/send?access_token=demo-secret"
GENERIC = "https://im.example.org/bot/demo-secret"
NOTE = Notification("mock-1", "高温告警", "温度 78.2°C\n请复核", {"unused": "omit"})


@pytest.fixture
def transport(monkeypatch):
    for name in ("DD_IM_WEBHOOK_URL", "DD_NOTIFY_ENABLED", "DD_NOTIFY_ALLOW_PRIVATE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DD_NOTIFY_HTTP_TIMEOUT_S", "2.5")
    monkeypatch.setattr(fetch, "_resolve", lambda host, resolver: ["93.184.216.34"])
    stub = Mock(return_value=fetch.RawResponse(200, b'{"errcode":0,"errmsg":"ok"}'))
    monkeypatch.setattr(fetch, "_default_transport", stub)
    return stub


def _send(url):
    return NotifierRegistry.default().send(NOTE, route=Route("im", url))


@pytest.mark.parametrize("url", [WECOM, DINGTALK])
def test_robot_text_and_receipt(transport, monkeypatch, url):
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", GENERIC)
    assert _send(url) == DeliveryResult(True, receipt="http_200")
    transport.assert_called_once()
    request = transport.call_args.args[0]
    assert request.url == url
    assert request.method == "POST" and request.timeout_s == 2.5
    assert request.ip == "93.184.216.34"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.body.decode("utf-8")) == {
        "msgtype": "text", "text": {"content": "高温告警\n温度 78.2°C\n请复核"},
    }


@pytest.mark.parametrize(("url", "provider"), [(WECOM, "wecom"), (DINGTALK, "dingtalk")])
def test_business_refusal_despite_http_success(transport, monkeypatch, caplog, url, provider):
    monkeypatch.setenv("DD_IM_WEBHOOK_URL", url)
    body = json.dumps({"errcode": 310000, "errmsg": f"private-response {url}"}).encode()
    transport.return_value = fetch.RawResponse(200, body)
    assert _send("") == DeliveryResult(False, detail=f"{provider}: business_error")
    transport.assert_called_once()
    assert "demo-secret" not in caplog.text and "private-response" not in caplog.text


@pytest.mark.parametrize("body", [
    b"", b"\xff", b"<html>private-response</html>", b"[]", b"null", b'{"code":0}',
    b'{"errcode":false}', b'{"errcode":"0"}', b'{"errcode":0.0}', b'{"errcode":null}',
    b'{"errcode":"demo-secret"}',
    pytest.param(b'{"errcode":0}' + b" " * 65536, id="oversized-receipt"),
])
def test_robot_requires_unambiguous_success(transport, body):
    transport.return_value = fetch.RawResponse(202, body)
    assert _send(DINGTALK) == DeliveryResult(False, detail="dingtalk: invalid_receipt")


@pytest.mark.parametrize("url", [
    GENERIC,
    "https://qyapi.weixin.qq.com.example.org/hook",
    "https://relay.example.org/oapi.dingtalk.com/robot/send",
])
def test_legacy_im_keeps_generic_protocol_and_empty_2xx(transport, url):
    transport.return_value = fetch.RawResponse(204)
    assert _send(url) == DeliveryResult(True, receipt="http_204")
    assert json.loads(transport.call_args.args[0].body) == {
        "msg_type": "text", "content": {"text": f"{NOTE.subject}\n{NOTE.body}"},
    }


@pytest.mark.parametrize("url", [WECOM, DINGTALK, GENERIC])
@pytest.mark.parametrize("status", [302, 307, 503])
def test_no_redirect_or_http_failure_override(transport, url, status):
    transport.return_value = fetch.RawResponse(
        status, b'{"errcode":0,"errmsg":"private-response"}', {"location": GENERIC},
    )
    result = _send(url)
    assert result == DeliveryResult(False, detail=f"HTTP {status}", receipt=f"http_{status}")
    transport.assert_called_once()


@pytest.mark.parametrize("url", [WECOM, DINGTALK, GENERIC])
def test_transport_error_redacted(transport, caplog, url):
    transport.side_effect = TimeoutError(f"private-response {url}")
    assert _send(url) == DeliveryResult(False, detail="im_transport_error")
    assert "demo-secret" not in caplog.text and "private-response" not in caplog.text


def test_unexpected_exception_does_not_reach_registry_log(transport, monkeypatch, caplog):
    monkeypatch.setattr(notifiers, "safe_request", Mock(side_effect=ValueError(WECOM)))
    assert _send(WECOM) == DeliveryResult(False, detail="im_delivery_error")
    assert "demo-secret" not in caplog.text
    transport.assert_not_called()


def test_no_target_or_unsafe_destination_never_posted(transport, monkeypatch):
    assert _send("").detail.startswith("no_target")
    assert _send("demo-secret://example.org") == DeliveryResult(False, detail="target_denied: IM")
    monkeypatch.setattr(fetch, "_resolve", lambda host, resolver: ["127.0.0.1"])
    assert _send(WECOM) == DeliveryResult(False, detail="target_denied: IM")
    transport.assert_not_called()


def test_public_then_private_resolution_never_posted(transport, monkeypatch):
    monkeypatch.setattr(fetch, "_resolve", Mock(side_effect=[["93.184.216.34"], ["127.0.0.1"]]))
    assert _send(DINGTALK) == DeliveryResult(False, detail="im_transport_error")
    transport.assert_not_called()


def test_configuring_robot_does_not_enable_dispatch(transport, monkeypatch):
    from data_dog.service.alerting import notify_alert
    from data_dog.storage import db

    monkeypatch.setenv("DD_IM_WEBHOOK_URL", WECOM)
    session = Mock(side_effect=AssertionError("disabled dispatch should not open a database"))
    monkeypatch.setattr(db, "session_scope", session)
    assert notify_alert("demo", NOTE.event_id) == {"dispatched": False, "reason": "disabled"}
    session.assert_not_called()
    transport.assert_not_called()

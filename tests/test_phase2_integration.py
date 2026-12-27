"""Deployment contracts. Render local configuration only, using synthetic values."""
import json
import os
import runpy
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "deploy" / "pilot"


def test_gateway_routes_trusted_writes_only():
    rules = (PILOT / "Caddyfile.orders").read_text(encoding="utf-8")
    for matcher, method, path in (
        ("rota", "PUT", "/api/dd/v1/oncall"),
        ("ack", "POST", "/api/dd/v1/alerts/*/ack"),
    ):
        block = rules.split(f"@{matcher} {{", 1)[1].split("}", 1)[0]
        assert f"method {method}" in block and f"path {path}" in block
        assert rules.index("request_header -X-DD-Order-Gateway") < rules.index(
            f'request_header @{matcher} X-DD-Order-Gateway "{{env.PILOT_ORDER_GATEWAY_TOKEN}}"'
        )
    assert "header_up X-Auth-Request-User {http.auth.user.id}" in rules
    assert "header_up -X-DD-Order-Token" in rules


def test_messaging_is_opt_in_and_the_target_stays_in_the_api(tmp_path):
    if not shutil.which("docker") or subprocess.run(
        ["docker", "compose", "version"], capture_output=True, timeout=20,
    ).returncode:
        pytest.skip("Docker Compose CLI unavailable")
    fake = runpy.run_path(str(ROOT / "tests" / "test_pilot_integration.py"))["VALUES"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PILOT_", "COMPOSE_"))}
    env.update(fake)
    blank = tmp_path / "empty.env"
    blank.touch()
    base = ["docker", "compose", "--env-file", str(blank), "-f", "compose.pilot.yaml",
            "-f", "deploy/pilot/orders.compose.yaml"]
    enabled = [*base, "-f", "deploy/pilot/notifications.compose.yaml"]
    failed = subprocess.run([*enabled, "config", "--quiet"], cwd=ROOT, env=env,
                            capture_output=True, timeout=30)
    assert failed.returncode and b"PILOT_IM_WEBHOOK_URL" in failed.stderr
    target = "https://example.invalid/robot?key=synthetic-test"
    env["PILOT_IM_WEBHOOK_URL"] = target
    for args in (base, enabled):
        result = subprocess.run([*args, "--profile", "mqtt", "config", "--format", "json"],
                                cwd=ROOT, env=env, check=True, capture_output=True, timeout=30)
        services = json.loads(result.stdout)["services"]
        api = services["api"]
        assert {"storage", "upstream"} <= set(api["networks"])
        assert "DD_ORDER_ACCESS" in api["environment"]
        assert not api.get("ports")
        assert all(target not in json.dumps(s) for name, s in services.items() if name != "api")
        if args is base:
            assert target not in json.dumps(api)
            assert api["environment"].get("DD_NOTIFY_ENABLED", "0") == "0"
            assert "notifications_outbound" not in api["networks"]
        else:
            assert "notifications_outbound" in api["networks"]
            assert api["environment"]["DD_IM_WEBHOOK_URL"] == target
            assert api["environment"]["DD_NOTIFY_ENABLED"] == "1"
            assert api["environment"]["DD_NOTIFY_ALLOW_PRIVATE"] == "0"

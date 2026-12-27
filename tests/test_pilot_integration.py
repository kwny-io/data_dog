"""Offline pilot contract: Compose settings -> Next proxy headers -> FastAPI -> SQLite."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service.app import _api_key_guard
from data_dog.service.fleet import Profile, register
from data_dog.service.routes.fleet import router
from data_dog.storage.db import init_db, session_scope

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "deploy" / "pilot"

# All values are synthetic. Neither a Docker daemon nor a running console is required.
VALUES = {
    "PILOT_TENANT": "site-01", "PILOT_HOST": "localhost", "PILOT_VERSION": "test",
    "PILOT_DB_ADMIN_PASSWORD": "a" * 64, "PILOT_DB_APP_PASSWORD": "b" * 64,
    "PILOT_DB_MIGRATOR_PASSWORD": "c" * 64, "PILOT_TENANT_KEY": "d" * 64,
    "PILOT_WEB_PASSWORD": "e" * 64, "PILOT_WEB_HASH": "unused",
    "PILOT_DISPATCHER": "alice", "PILOT_TECHNICIAN": "bob", "PILOT_REVIEWER": "cara",
    "PILOT_DISPATCHER_HASH": "example1", "PILOT_TECHNICIAN_HASH": "example2",
    "PILOT_REVIEWER_HASH": "example3", "PILOT_ORDER_PROXY_TOKEN": "f" * 64,
    "PILOT_ORDER_GATEWAY_TOKEN": "7" * 64,
}


def test_gateway_binds_the_authenticated_login():
    rules = (PILOT / "Caddyfile.orders").read_text(encoding="utf-8")
    assert "basic_auth bcrypt" in rules
    assert "header_up X-Auth-Request-User {http.auth.user.id}" in rules
    assert "header_up -X-DD-Order-Token" in rules
    assert "header_up -X-DD-Order-User" in rules
    assert rules.index("request_header -X-DD-Order-Gateway") < rules.index(
        "request_header @orders X-DD-Order-Gateway"
    )
    assert "/api/dd/v1/fleet/orders /api/dd/v1/fleet/orders/*" in rules


@pytest.fixture
def services(tmp_path):
    if not shutil.which("docker") or subprocess.run(
        ["docker", "compose", "version"], capture_output=True, timeout=20
    ).returncode:
        pytest.skip("Docker Compose CLI unavailable")
    blank = tmp_path / "empty.env"
    blank.touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PILOT_", "COMPOSE_"))}
    cmd = ["docker", "compose", "--env-file", str(blank), "-f", "compose.pilot.yaml",
           "-f", "deploy/pilot/orders.compose.yaml", "config", "--format", "json"]
    result = subprocess.run(cmd, check=True, cwd=ROOT, env={**env, **VALUES},
                            capture_output=True, timeout=30)
    return json.loads(result.stdout)["services"]


def test_overlay_isolates_credentials_and_keeps_console_gate(services):
    web, api, gateway = (services[s]["environment"] for s in ("web", "api", "caddy"))
    assert web["DD_WEB_ALLOW_ANONYMOUS"] == "0"
    assert web["DD_WEB_BASIC_AUTH"] == "operator:" + gateway["PILOT_WEB_PASSWORD"]
    assert web["DD_WEB_ORDER_GATEWAY_TOKEN"] == gateway["PILOT_ORDER_GATEWAY_TOKEN"]
    assert web["DD_WEB_ORDER_PROXY_TOKEN"] == api["DD_ORDER_PROXY_TOKEN"]
    assert api["DD_ORDER_PROXY_TOKEN"] not in gateway.values()
    assert gateway["PILOT_ORDER_GATEWAY_TOKEN"] not in api.values()
    assert all(not s.get("ports") for n, s in services.items() if n != "caddy")
    files = [v for v in services["caddy"]["volumes"] if v["target"] == "/etc/caddy/Caddyfile"]
    assert len(files) == 1 and files[0]["source"].endswith("Caddyfile.orders")
    assert files[0]["read_only"]


def test_personal_accounts_from_proxy_to_order_history(services, tmp_path, monkeypatch):
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 24:
        pytest.skip("Node 24+ required for this native TypeScript integration check")
    # Simulate the three successful Basic logins at Caddy's upstream boundary.
    js = """
    import {readFileSync} from 'node:fs';
    import * as proxy from './web/lib/api/proxy.ts';
    const {web, caddy} = JSON.parse(readFileSync(0, 'utf8'));
    const cfg = proxy.resolveProxyConfig(proxy.proxyEnvForRoute('POST', ['v1','fleet','orders'], web));
    const result = {};
    for (const key of ['PILOT_DISPATCHER', 'PILOT_TECHNICIAN', 'PILOT_REVIEWER']) {
      const h = new Headers({
        'x-auth-request-user': caddy[key],
        authorization: 'Basic ' + Buffer.from('operator:' + caddy.PILOT_WEB_PASSWORD).toString('base64'),
        'x-dd-order-gateway': caddy.PILOT_ORDER_GATEWAY_TOKEN,
      });
      result[caddy[key]] = Object.fromEntries(proxy.buildUpstreamHeaders(h, cfg));
    }
    console.log(JSON.stringify(result));
    """
    envs = {k: services[k]["environment"] for k in ("web", "caddy")}
    headers = json.loads(subprocess.check_output(
        [node, "--input-type=module", "-e", js], cwd=ROOT, input=json.dumps(envs).encode(), timeout=30,
    ))
    url = f"sqlite:///{(tmp_path / 'site.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    for key in ("DD_TENANT_KEYS", "DD_ORDER_ACCESS", "DD_ORDER_PROXY_TOKEN"):
        monkeypatch.setenv(key, services["api"]["environment"][key])
    init_db(url)
    with session_scope(tenant_id=VALUES["PILOT_TENANT"]) as session:
        register(session, VALUES["PILOT_TENANT"], Profile(serial="A", source="simulation", channel="file"))
    app = FastAPI()
    app.middleware("http")(_api_key_guard)
    app.include_router(router)
    with TestClient(app) as client:
        path = "/v1/fleet/orders"
        request = {"device_id": "fleet.simulation.A", "component": "motor",
                   "title": "inspection", "owner": "bob"}
        assert client.post(path, json=request, headers=headers["bob"]).status_code == 403
        ticket = client.post(path, json=request, headers=headers["alice"]).json()["order"]
        path += "/" + ticket["id"]
        repair = {"action": "repair", "revision": ticket["revision"], "note": "checked"}
        ticket = client.post(path, json=repair, headers=headers["bob"]).json()["order"]
        review = {"action": "pass", "revision": ticket["revision"], "note": "verified"}
        assert client.post(path, json=review, headers=headers["bob"]).status_code == 403
        ticket = client.post(path, json=review, headers=headers["cara"]).json()["order"]
        assert ticket["state"] == "closed"
        assert [h["actor"] for h in ticket["history"]] == ["alice", "bob", "cara"]

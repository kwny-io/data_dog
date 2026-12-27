"""Offline checks for the standalone pilot. No daemon, broker or database needed."""

import importlib.util
import json
import re
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
PILOT = DEPLOY / "pilot"
COMPOSE = yaml.safe_load((ROOT / "compose.pilot.yaml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]


def _script(name):
    spec = importlib.util.spec_from_file_location(f"pilot_{name}", PILOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_isolated_default_stack():
    assert COMPOSE["name"] == "data-dog-pilot"
    assert {k for k, v in SERVICES.items() if not v.get("profiles")} == {
        "db",
        "migrate",
        "api",
        "web",
        "caddy",
    }
    assert {k: v["ports"] for k, v in SERVICES.items() if "ports" in v} == {
        "caddy": ["${PILOT_BIND_IP:-127.0.0.1}:443:443"]
    }
    assert all(not ({"network_mode", "privileged", "env_file"} & set(s)) for s in SERVICES.values())
    assert COMPOSE["networks"]["storage"]["internal"]
    assert COMPOSE["networks"]["upstream"]["internal"]
    assert "storage" not in SERVICES["web"]["networks"]
    assert SERVICES["caddy"]["networks"] == ["gateway"]
    assert "pgdata:/var/lib/postgresql/data" in SERVICES["db"]["volumes"]
    assert "caddy_data:/data" in SERVICES["caddy"]["volumes"]


def test_readiness_dependencies_and_one_shot():
    for child, parent in (
        ("migrate", "db"),
        ("api", "db"),
        ("web", "api"),
        ("caddy", "web"),
        ("collector", "api"),
    ):
        assert SERVICES[child]["depends_on"][parent]["condition"] == "service_healthy"
        assert SERVICES[parent]["healthcheck"]["test"][0] == "CMD"
    for child in ("api", "collector"):
        assert SERVICES[child]["depends_on"]["migrate"]["condition"] == (
            "service_completed_successfully"
        )
    assert SERVICES["migrate"]["restart"] == "no"
    assert SERVICES["migrate"]["healthcheck"]["disable"]
    assert SERVICES["migrate"]["image"] == SERVICES["api"]["image"]
    assert "127.0.0.1" in SERVICES["db"]["healthcheck"]["test"]
    assert "/readyz" in SERVICES["api"]["healthcheck"]["test"][-1]
    check = SERVICES["web"]["healthcheck"]["test"][-1]
    assert "process.env.DD_WEB_BASIC_AUTH" in check
    assert "/api/dd/v1/fleet/overview" in check
    assert "${" not in check


def test_console_credentials_and_reverse_proxy():
    web = SERVICES["web"]
    api = SERVICES["api"]["environment"]
    env = web["environment"]
    assert web["build"]["context"] == "./web"
    assert web["build"]["args"] == {"NEXT_PUBLIC_API_BASE_URL": "/api/dd"}
    assert env["DD_WEB_API_BASE_URL"] == "http://api:8000"
    assert env["DD_WEB_ALLOW_ANONYMOUS"] == env["DD_WEB_TRUST_PROXY_AUTH"] == "0"
    assert env["DD_WEB_BASIC_AUTH"].startswith("operator:${PILOT_WEB_PASSWORD:?")
    assert json.loads(api["DD_TENANT_KEYS"]) == {env["DD_WEB_TENANT"]: env["DD_WEB_API_KEY"]}
    assert api["DD_PUBLIC_BASE_URL"].endswith("/api/dd")
    assert "DD_API_KEY" not in api
    assert env["DD_WEB_API_KEY"].startswith("${PILOT_TENANT_KEY:?")
    caddy = (DEPLOY / "Caddyfile.pilot").read_text(encoding="utf-8")
    assert "tls internal" in caddy and "basic_auth bcrypt {" in caddy
    assert "operator {$PILOT_WEB_HASH}" in caddy
    assert re.findall(r"reverse_proxy (\S+)", caddy) == ["web:3000"]
    assert "bind 127.0.0.1" in caddy
    assert "header_up -Authorization" not in caddy
    for header in ("X-Auth-Request-User", "X-Tenant-Id", "X-API-Key"):
        assert f"header_up -{header}" in caddy
    assert set(SERVICES["caddy"]["environment"]) == {"PILOT_HOST", "PILOT_WEB_HASH"}


def test_example_is_inert_and_no_required_secret_has_a_default():
    raw = (DEPLOY / "pilot.env.example").read_text(encoding="utf-8")
    fields = dict(line.split("=", 1) for line in raw.splitlines() if line.startswith("PILOT_"))
    config = (ROOT / "compose.pilot.yaml").read_text(encoding="utf-8")
    overlay = (PILOT / "orders.compose.yaml").read_text(encoding="utf-8")
    personal = {
        "PILOT_DISPATCHER", "PILOT_TECHNICIAN", "PILOT_REVIEWER",
        "PILOT_DISPATCHER_HASH", "PILOT_TECHNICIAN_HASH", "PILOT_REVIEWER_HASH",
        "PILOT_ORDER_GATEWAY_TOKEN", "PILOT_ORDER_PROXY_TOKEN",
    }
    base = set(re.findall(r"\$\{(PILOT_\w+):", config))
    assert base.isdisjoint(personal)
    assert base | personal == set(fields)
    assert set(re.findall(r"\$\{(PILOT_\w+)", overlay)) - base == personal
    for key in personal:
        assert not fields[key].strip("'")
        assert "${" + key + ":?" in overlay
    for key in (
        "PILOT_DB_ADMIN_PASSWORD",
        "PILOT_DB_MIGRATOR_PASSWORD",
        "PILOT_DB_APP_PASSWORD",
        "PILOT_TENANT_KEY",
        "PILOT_WEB_PASSWORD",
        "PILOT_WEB_HASH",
    ):
        assert not fields[key].strip("'")
        assert "${" + key + ":?" in config
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert {
        ".dev-logs",
        ".claude",
        "*.db-wal",
        "*.db-shm",
        "*.sqlite3-wal",
        "*.sqlite3-shm",
        "*.sqlite-journal",
    } <= set(ignored)


def test_runtime_has_no_schema_owner_or_ddl():
    sql = (PILOT / "01-roles.sql").read_text(encoding="utf-8")
    for role in ("pilot_app", "pilot_migrator"):
        statement = sql.split(f"CREATE ROLE {role} ", 1)[1].split(";")[0]
        assert "NOSUPERUSER" in statement and "NOBYPASSRLS" in statement
        assert "NOCREATEROLE" in statement
    assert "REVOKE ALL ON SCHEMA public FROM PUBLIC" in sql
    assert "GRANT USAGE, CREATE ON SCHEMA public TO pilot_migrator" in sql
    assert "GRANT USAGE ON SCHEMA public TO pilot_app" in sql
    assert "pilot_migrator:" in SERVICES["migrate"]["environment"]["DD_DATABASE_URL"]
    for name in ("api", "collector"):
        env = SERVICES[name]["environment"]
        assert env["DD_AUTO_MIGRATE"] == env["DD_PARTITION_AUTO_ENSURE"] == "0"
        assert env["DD_STREAM_ENABLED"] == env["DD_INVESTIGATE_OFFLINE"] == "0"
        assert env["DD_STATE_BACKEND"] == "postgres"
        assert "pilot_app:${PILOT_DB_APP_PASSWORD:?" in env["DD_DATABASE_URL"]
        assert "PILOT_DB_ADMIN_PASSWORD" not in str(env)
        assert "PILOT_DB_MIGRATOR_PASSWORD" not in str(env)


def test_migration_grants_after_success_only(monkeypatch):
    script = _script("migrate")
    url = "postgresql+psycopg://pilot_migrator@db/pilot"
    monkeypatch.setattr(script, "database_url", lambda: url)
    upgrade = Mock(side_effect=RuntimeError("mock failure"))
    monkeypatch.setattr(script, "upgrade_head", upgrade)
    monkeypatch.setattr(script, "current_revision", Mock(return_value="rev"))
    conn = Mock()
    engine = Mock()
    engine.return_value.begin.return_value = nullcontext(conn)
    monkeypatch.setattr(script, "create_engine", engine)
    with pytest.raises(RuntimeError, match="mock failure"):
        script.main()
    engine.assert_not_called()
    upgrade.side_effect = None
    script.main()
    assert conn.exec_driver_sql.call_args_list == [
        call("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pilot_app"),
        call("REVOKE INSERT, UPDATE, DELETE ON TABLE public.alembic_version FROM pilot_app"),
        call("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pilot_app"),
    ]
    monkeypatch.setattr(script, "database_url", lambda: "postgresql://pilot_app@db/pilot")
    with pytest.raises(RuntimeError, match="pilot_migrator"):
        script.main()
    assert upgrade.call_count == 2


@pytest.fixture
def collector(monkeypatch):
    monkeypatch.setenv("PILOT_MQTT_HOST", "broker.example.invalid")
    monkeypatch.setenv("PILOT_MQTT_USER", "mock")
    monkeypatch.setenv("PILOT_MQTT_PASSWORD", "fake")
    monkeypatch.setenv("DD_FLEET_MQTT_PREFIX", "site/")
    return _script("collector")


def test_collector_profile_and_volume(collector, monkeypatch):
    service = SERVICES["collector"]
    assert service["profiles"] == ["mqtt"]
    assert service["build"]["additional_contexts"] == {"pilot_api": "service:api"}
    assert "spool:" + service["environment"]["DD_FLEET_SPOOL_DIR"] in service["volumes"]
    dockerfile = (PILOT / "Collector.Dockerfile").read_text(encoding="utf-8")
    assert "paho-mqtt==" in dockerfile and "chown appuser /var/lib/data-dog/spool" in dockerfile
    assert "USER appuser" in dockerfile
    assert collector.mqtt_endpoint() == "mqtts://broker.example.invalid:8883"
    for key, invalid in (
        ("PILOT_MQTT_PASSWORD", ""),
        ("PILOT_MQTT_USER", " "),
        ("PILOT_MQTT_HOST", "tcp://broker:1883"),
        ("DD_FLEET_MQTT_PREFIX", "+/"),
    ):
        with monkeypatch.context() as patch:
            patch.setenv(key, invalid)
            with pytest.raises(ValueError):
                collector.mqtt_endpoint()


def test_mqtt_tls_identity_and_resubscribe(collector, monkeypatch):
    mqtt = pytest.importorskip("paho.mqtt.client")
    client = Mock()
    monkeypatch.setattr(mqtt, "Client", Mock(return_value=client))
    worker = SimpleNamespace(tenant="local", prefix="site/", mqtt=collector.mqtt_endpoint())
    spec = {"id": "dog-1", "topic": "site/device-1", "channel": "mqtt"}
    with pytest.raises(ValueError, match="scope"):
        collector.PilotCollector.open(worker, {**spec, "topic": "another/device-1"})
    source = collector.PilotCollector.open(worker, spec)
    client.username_pw_set.assert_called_once_with("mock", "fake")
    client.tls_set.assert_called_once_with()
    client.connect.assert_called_once_with("broker.example.invalid", 8883, keepalive=60)
    for _ in range(2):
        client.on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
    assert client.subscribe.call_args_list == [call("site/device-1", qos=1)] * 2
    assert not source.subscribed.is_set()
    client.on_subscribe(client, None, 1, [SimpleNamespace(is_failure=True)], None)
    assert not source.subscribed.is_set()
    client.on_subscribe(client, None, 2, [SimpleNamespace(is_failure=False)], None)
    assert source.subscribed.is_set()
    client.on_disconnect(client, None, None, None, None)
    assert not source.subscribed.is_set()
    source.close()


def test_collector_health_is_bound_to_current_node(tmp_path, collector, monkeypatch):
    node = tmp_path / "node"
    node.write_text("current", encoding="utf-8")
    monkeypatch.setattr(collector, "NODE_FILE", node)
    monkeypatch.setattr(collector, "time", SimpleNamespace(time=lambda: 100))
    session = Mock()
    scope = Mock(return_value=nullcontext(session))
    monkeypatch.setattr(collector, "session_scope", scope)
    row = SimpleNamespace(heartbeat=99, details={"mqtt": True})
    session.get.return_value = row
    assert collector.healthy("site")
    scope.assert_called_once_with(tenant_id="site")
    session.get.assert_called_once_with(collector.FleetNode, ("site", "current"))
    row.heartbeat = 69
    assert not collector.healthy("site")
    row.heartbeat = 99
    row.details.update(stopped=True)
    assert not collector.healthy("site")
    row.details.update(stopped=False, errors={"device": "failed"})
    assert not collector.healthy("site")


def test_heartbeat_reports_unconfirmed_subscription(collector, monkeypatch):
    monkeypatch.setattr(collector.Collector, "status", lambda self: {"errors": {}})
    subscribed = Mock()
    worker = object.__new__(collector.PilotCollector)
    worker._capture_lock = nullcontext()
    worker.sources = {"device-1": (1, SimpleNamespace(subscribed=subscribed))}
    subscribed.is_set.return_value = False
    assert worker.status()["errors"] == {"device-1": "MQTT subscription unavailable"}
    subscribed.is_set.return_value = True
    assert worker.status()["errors"] == {}

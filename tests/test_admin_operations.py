"""Management operations, with a temporary SQLite database and injected identity."""

import os
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from data_dog.service import admin_operations as ops
from data_dog.service.routes.admin_operations import router
from data_dog.storage import db
from data_dog.storage.models import FleetNode


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "private-name.sqlite"
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{path.as_posix()}")
    monkeypatch.setenv("DD_ADMIN_DIR", str(tmp_path))
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    engine = db.get_engine()
    assert engine.url.database == path.as_posix()
    FleetNode.__table__.create(engine)
    identity = {"username": "operator", "role": "admin", "tenant": "a"}
    app = FastAPI()

    @app.middleware("http")
    async def authenticated(request, call_next):
        request.state.admin = identity
        return await call_next(request)

    app.include_router(router)
    try:
        with TestClient(app) as client:
            yield client, identity
    finally:
        engine.dispose()


def seed(*nodes):
    with db.session_scope(tenant_id="a") as session:
        for tenant, key, age, details in nodes:
            session.add(
                FleetNode(
                    tenant_id=tenant, node_id=key, heartbeat=time.time() - age, details=details
                )
            )


def test_real_host_and_no_nodes(site, tmp_path):
    client, _ = site
    response = client.get("/v1/admin/operations")
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert str(tmp_path) not in response.text and "private-name" not in response.text
    data = response.json()
    assert data["ok"] and data["status"] != "healthy"
    assert data["process"]["pid"] == os.getpid()
    assert data["process"]["cpu_seconds"] >= 0 and data["process"]["python_threads"] >= 1
    if sys.platform in ("linux", "win32"):
        assert data["process"]["rss_bytes"] > 0
        assert data["memory"]["total_bytes"] > 0 and data["disk"]["total_bytes"] > 0
        assert data["cpu"]["pending"] or 0 <= data["cpu"]["percent"] <= 100
    assert data["database"]["available"] and data["database"]["latency_ms"] >= 0
    assert data["collectors"] == {
        "nodes": [],
        "online": 0,
        "online_backlog": None,
        "truncated": False,
    }


@pytest.mark.parametrize("role", ["admin", "device"])
def test_scope_redaction_restart_and_stale_queues(site, role):
    client, identity = site
    identity["role"] = role
    seed(
        ("a", "old-private", 120, {"spool_id": "private-node", "backlog": 555}),
        (
            "a",
            "private-host",
            1,
            {
                "spool_id": "private-node",
                "backlog": 11,
                "quarantined": 3,
                "spool_used_bytes": 80,
                "spool_limit_bytes": 100,
                "oldest_pending": time.time() - 310,
                "errors": {"device": "secret-token"},
                "diagnostics": {"log": "/sensitive/user/data"},
            },
        ),
        ("a", "stale-host", 40, {"backlog": 21}),
        ("a", "paused-host", 2, {"stopped": True, "backlog": 17}),
        ("b", "other-site", 0, {"backlog": 999, "errors": {"a": "tenant-b-secret"}}),
    )
    response = client.get("/v1/admin/operations?tenant=b&actor=test", headers={"X-Tenant-Id": "b"})
    data = response.json()
    fleet = data["collectors"]
    assert len(fleet["nodes"]) == 3 and fleet["online"] == 1 and fleet["online_backlog"] == 11
    assert {n["state"] for n in fleet["nodes"]} == {"online", "offline", "stopped"}
    online = next(n for n in fleet["nodes"] if n["state"] == "online")
    assert online["quarantined"] == 3 and online["oldest_age_seconds"] >= 300
    assert "缓存占用达到 80%" in online["issues"] and "采集异常" in online["issues"]
    assert {a["code"] for a in data["alerts"]} >= {"queue", "offline"}
    for forbidden in (
        "secret",
        "private-host",
        "private-node",
        "stale-host",
        "other-site",
        "/sensitive",
    ):
        assert forbidden not in response.text


@pytest.mark.parametrize("role", ["viewer", "dispatcher", "technician", "reviewer", "", "unknown"])
def test_disallowed_roles_never_probe(site, monkeypatch, role):
    client, identity = site
    identity["role"] = role
    monkeypatch.setattr(ops, "_probe", lambda _: pytest.fail("unauthorized probe"))
    assert client.get("/v1/admin/operations?role=admin").status_code == 403


def test_missing_site_or_session_and_no_mutations(site):
    client, identity = site
    identity["tenant"] = ""
    assert client.get("/v1/admin/operations?tenant=a").status_code == 403
    identity.clear()
    assert client.get("/v1/admin/operations").status_code == 403
    assert client.post("/v1/admin/operations").status_code == 405


def test_unavailable_database_preserves_host_data_without_error_text(site, monkeypatch):
    client, _ = site

    def disconnected():
        raise OSError("postgresql://operator:secret@private-host/db")

    monkeypatch.setattr(db, "get_engine", disconnected)
    response = client.get("/v1/admin/operations")
    data = response.json()
    assert data["status"] == "critical" and data["collectors"] is None
    assert not data["database"]["available"] and data["process"]["pid"] == os.getpid()
    assert data["database"]["latency_ms"] >= 0
    assert "secret" not in response.text and "private-host" not in response.text


def test_missing_node_table_does_not_mask_connectivity(site):
    client, _ = site
    FleetNode.__table__.drop(db.get_engine())
    data = client.get("/v1/admin/operations").json()
    assert data["database"]["available"] and data["collectors"] is None
    assert "collectors" in {a["code"] for a in data["alerts"]}


def test_missing_sqlite_file_not_created(tmp_path, monkeypatch):
    missing = tmp_path / "absent.db"
    engine = db.get_engine(f"sqlite:///{missing.as_posix()}")
    monkeypatch.setattr(db, "get_engine", lambda: engine)
    try:
        probe, fleet = ops._probe("a")
        assert not probe["available"] and fleet is None and not missing.exists()
    finally:
        engine.dispose()


def test_cpu_deltas_cached_and_unavailable(monkeypatch):
    now = iter([0, 0.1, 1, 2, 3])
    ticks = iter([(100, 20), (200, 45), (30, 0)])
    monkeypatch.setattr(ops, "time", SimpleNamespace(monotonic=lambda: next(now)))
    monkeypatch.setattr(ops, "_cpu_ticks", lambda: next(ticks))
    sampler = ops._CpuSampler()
    assert sampler.sample()["pending"]
    assert sampler.sample()["percent"] is None
    assert sampler.sample() == {"percent": 75.0, "pending": False}
    assert sampler.sample()["pending"]

    def unavailable():
        raise PermissionError("hidden path")

    monkeypatch.setattr(ops, "_cpu_ticks", unavailable)
    assert sampler.sample() == {"percent": None, "pending": False}


def test_host_pressure_and_unknown_queue(site, monkeypatch):
    client, _ = site
    seed(
        ("a", "one", 0, {"backlog": True, "quarantined": -1, "spool_limit_bytes": 0}),
        ("a", "two", 2, {"backlog": 0}),
    )
    monkeypatch.setattr(ops, "_disk_bytes", lambda: (1000, 20))
    monkeypatch.setattr(ops, "_memory_bytes", lambda: (0, 0))
    data = client.get("/v1/admin/operations").json()
    assert data["memory"] is None and data["disk"]["percent"] == 98
    assert data["status"] == "critical"
    assert data["collectors"]["online_backlog"] is None
    first, second = data["collectors"]["nodes"]
    assert (
        first["backlog"] is None and first["quarantined"] is None and first["limit_bytes"] is None
    )
    assert second["backlog"] == 0


def test_future_heartbeat_and_incomplete_snapshot():
    now = 500
    row = SimpleNamespace(node_id="A", details={"backlog": 0}, heartbeat=now)
    assert ops._collectors([row], "a", now)["online_backlog"] == 0
    truncated = ops._collectors([row] * 201, "a", now)
    assert truncated["truncated"] and truncated["online_backlog"] is None
    assert ops._collectors([row], "a", now - 1)["nodes"][0]["state"] == "unknown"


def test_linux_counters_do_not_double_count_guests(tmp_path, monkeypatch):
    files = {
        "/proc/stat": "cpu 100 20 30 130 20 4 6 10 80 11\ncpu0 1 2 3 4",
        "/proc/meminfo": "MemTotal: 400 kB\nMemAvailable: 123 kB\nMemFree: 20 kB",
        "/proc/self/status": "Name: test\nVmRSS: 87 kB\n",
    }
    paths = {}
    for index, (name, contents) in enumerate(files.items()):
        path = tmp_path / str(index)
        path.write_text(contents, encoding="ascii")
        paths[name] = path
    monkeypatch.setattr(ops, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(ops, "Path", paths.__getitem__)
    assert ops._cpu_ticks() == (320, 150)
    assert ops._memory_bytes() == (400 * 1024, 123 * 1024)
    assert ops._rss_bytes() == 87 * 1024


def test_complete_healthy_site_and_partial_queue(site, monkeypatch):
    client, _ = site
    monkeypatch.setattr(ops._cpu, "sample", lambda: {"percent": 3.0, "pending": False})
    monkeypatch.setattr(ops, "_memory_bytes", lambda: (200, 150))
    monkeypatch.setattr(ops, "_disk_bytes", lambda: (200, 150))
    monkeypatch.setattr(ops, "_rss_bytes", lambda: 1024)
    seed(
        (
            "a",
            "first",
            1,
            {"backlog": 0, "quarantined": 0, "spool_used_bytes": 0, "spool_limit_bytes": 100},
        )
    )
    data = client.get("/v1/admin/operations").json()
    assert data["status"] == "healthy" and not data["alerts"]
    seed(("a", "legacy", 0, {"backlog": 0}))
    data = client.get("/v1/admin/operations").json()
    assert data["status"] == "partial" and data["collectors"]["online_backlog"] == 0

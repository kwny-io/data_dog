"""All databases, archives and filesystem probes are disposable and local."""
import os
import sqlite3
import time
from contextlib import closing

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from data_dog.service import admin_data as store
from data_dog.service.routes.admin_data import router
from data_dog.storage import repository
from data_dog.storage.db import init_db, reset_engine, session_scope
from data_dog.storage.models import FleetDevice

BASE = "/v1/admin/data"
BACKUPS = f"{BASE}/backups"
CLEAN = f"{BASE}/cleanup"


def add_device(number, tenant="site"):
    with session_scope(tenant_id=tenant) as db:
        db.add(FleetDevice(tenant_id=tenant, device_id=number, serial=number,
                           channel="file", source="simulation"))


@pytest.fixture()
def site(tmp_path, monkeypatch):
    admin_dir = tmp_path / "private"
    admin_dir.mkdir()
    monkeypatch.setenv("DD_ADMIN_DIR", str(admin_dir))
    monkeypatch.setenv("DD_ADMIN_TENANT", "site")
    url = "sqlite:///" + (tmp_path / "business.sqlite3").as_posix()
    monkeypatch.setenv("DD_DATABASE_URL", url)
    reset_engine()
    init_db(url)
    add_device("SIM-01")
    app = FastAPI()
    admin = {"username": "alice", "tenant": "site", "role": "admin"}

    @app.middleware("http")
    async def authenticated(request: Request, call_next):
        request.state.admin = admin.copy()
        return await call_next(request)

    app.include_router(router)
    try:
        with TestClient(app) as client:
            yield client, admin, admin_dir / "backups"
    finally:
        reset_engine()


def created(client):
    r = client.post(BACKUPS)
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["fleet_devices"] == 1
    return r.json()["id"]


def snapshot(root, key):
    return root / f"dd-{key}.sqlite3"


def age(root, *ids):
    with closing(sqlite3.connect(root / "catalog.sqlite3")) as db, db:
        for index, key in enumerate(ids):
            db.execute("UPDATE snapshots SET created=? WHERE id=?",
                       (time.time() - 60 * 86400 + index, key))


def preview(client):
    r = client.post(CLEAN + "/preview", json={"days": 30})
    assert r.status_code == 200, r.text
    return r.json()


def confirm(client, plan, text="确认清理"):
    return client.post(CLEAN, json={"preview_id": plan["preview_id"], "confirm": text})


def test_live_wal_snapshot_check_drill_and_audit(site, tmp_path):
    client, _, root = site
    initial = client.get(BASE).json()
    assert initial["online"] and initial["database_bytes"] > 0 and initial["free_bytes"] > 0
    assert initial["items"] == [] and initial["counts"]["fleet_devices"] == 1
    assert not root.exists()
    with closing(sqlite3.connect(tmp_path / "business.sqlite3")) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE fleet_devices SET serial='committed-in-wal'")
        writer.commit()
        writer.execute("UPDATE fleet_devices SET serial='uncommitted'")
        # Avoid blocking the service's own audit write on a separate connection.
        writer.rollback()
        key = created(client)
    with closing(sqlite3.connect(snapshot(root, key))) as check:
        assert check.execute("SELECT serial FROM fleet_devices").fetchone()[0] == "committed-in-wal"
    add_device("SIM-02")
    for operation in ("verify", "drill"):
        result = client.post(f"{BACKUPS}/{key}/{operation}")
        assert result.status_code == 200 and result.json()["verified"]
        assert result.json()["drilled"] == (operation == "drill")
        assert result.json()["counts"]["fleet_devices"] == 1
        assert str(tmp_path) not in result.text and "committed-in-wal" not in result.text
    live = client.get(BASE).json()
    assert live["counts"]["fleet_devices"] == 2
    assert live["items"][0]["drilled_at"] and not live["items"][0]["changed"]
    assert not list(root.glob("drill-*"))
    assert client.get(f"{BACKUPS}/{key}/download").status_code == 404
    with session_scope(tenant_id="site") as db:
        entries = repository.list_audit(db, tenant_id="site")
    assert {e["action"] for e in entries} == {"admin.data." + a for a in ("create", "verify", "drill")}
    assert all(e["actor"] == "alice" and e["outcome"] == "allowed" for e in entries)


def test_all_writes_require_authenticated_site_admin(site, monkeypatch):
    client, actor, root = site
    actor["role"] = "viewer"
    for url in (BACKUPS, BACKUPS + "/x/verify", BACKUPS + "/x/drill", CLEAN, CLEAN + "/preview"):
        assert client.post(url, headers={"X-Role": "admin"}).status_code == 403
    assert client.get(BASE).status_code == 403
    actor.update(role="admin", tenant="other")
    assert client.get(BASE, headers={"X-Tenant-Id": "site"}).status_code == 403
    actor["tenant"] = "site"
    monkeypatch.delenv("DD_ADMIN_DIR")
    assert client.post(BACKUPS).status_code == 404
    assert not root.exists()


def test_multiple_tenants_block_all_file_operations(site):
    client, _, _ = site
    key = created(client)
    add_device("other-device", "foreign-tenant")
    result = client.get(BASE)
    assert not result.json()["online"] and not result.json()["items"]
    assert result.json()["counts"]["fleet_devices"] == 1
    assert "foreign-tenant" not in result.text and key not in result.text
    for url in (BACKUPS, f"{BACKUPS}/{key}/drill", CLEAN + "/preview"):
        assert client.post(url).status_code == 409


def test_preview_is_bound_to_actor_and_protects_newest_valid(site):
    client, admin, root = site
    old, valid, broken = [created(client) for _ in range(3)]
    age(root, old, valid, broken)
    path = snapshot(root, broken)
    before = path.stat()
    with path.open("r+b") as stream:
        stream.write(b"X")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    stray = snapshot(root, "e" * 32)
    stray.write_bytes(b"not ours")
    assert client.post(f"{BACKUPS}/{broken}/verify").status_code == 409
    assert client.post(f"{BACKUPS}/{broken}/drill").status_code == 409
    plan = preview(client)
    assert plan["protected_id"] == valid and plan["ids"] == [old] and plan["skipped"] == 1
    assert confirm(client, plan, "yes").status_code == 422
    admin["username"] = "bob"
    assert confirm(client, plan).status_code == 409
    admin["username"] = "alice"
    assert snapshot(root, old).exists()
    result = confirm(client, plan)
    assert result.status_code == 200 and result.json()["removed"] == 1
    assert confirm(client, plan).status_code == 409
    assert not snapshot(root, old).exists()
    assert snapshot(root, valid).is_file() and path.is_file() and stray.read_bytes() == b"not ours"


def test_stale_or_expired_plan_and_bad_arguments_do_not_delete(site):
    client, _, root = site
    old, latest = created(client), created(client)
    age(root, old, latest)
    for days in (0, 3651, True, 1.5, "1"):
        assert client.post(CLEAN + "/preview", json={"days": days}).status_code == 422
    plan = preview(client)
    with closing(sqlite3.connect(root / "catalog.sqlite3")) as db, db:
        db.execute("UPDATE previews SET expires=0")
    assert confirm(client, plan).status_code == 409
    plan = preview(client)
    created(client)
    assert confirm(client, plan).status_code == 409
    assert all(snapshot(root, k).is_file() for k in (old, latest))


def test_protected_file_changes_after_preview_abort_cleanup(site):
    client, _, root = site
    old, latest = created(client), created(client)
    age(root, old, latest)
    plan = preview(client)
    assert plan["ids"] == [old] and plan["protected_id"] == latest
    snapshot(root, latest).write_bytes(b"broken after preview")
    assert confirm(client, plan).status_code == 409
    assert client.post(f"{BACKUPS}/{old}/verify").status_code == 200
    assert preview(client)["ids"] == []


def test_drill_mismatch_rejects_and_removes_scratch(site, monkeypatch):
    client, _, root = site
    key = created(client)
    original = store._validate

    def mismatch(db, tenant):
        counts = original(db, tenant)
        if os.path.basename(db.execute("PRAGMA database_list").fetchone()[2]).startswith("drill-"):
            counts["fleet_devices"] += 1
        return counts

    monkeypatch.setattr(store, "_validate", mismatch)
    assert client.post(f"{BACKUPS}/{key}/drill").status_code == 409
    assert not list(root.glob("drill-*"))
    assert client.get(BASE).json()["items"][0]["drilled_at"] is None
    assert client.post(f"{BACKUPS}/{key}/verify").status_code == 200


def test_reject_paths_unknown_files_and_hard_links(site, tmp_path):
    client, _, root = site
    assert client.post(BACKUPS, json={"path": "secret", "actor": "other"}).status_code == 422
    assert client.post(BACKUPS + "?target=x").status_code == 422
    key = created(client)
    for bad in ("..%5Csecret", "C%3Aevil", "a" * 31, "A" * 32):
        assert client.post(f"{BACKUPS}/{bad}/verify").status_code == 422
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"secret")
    snapshot(root, "a" * 32).write_bytes(b"foreign")
    assert client.post(f"{BACKUPS}/{'a' * 32}/verify").status_code == 404
    owned = snapshot(root, key)
    owned.unlink()
    os.link(foreign, owned)
    assert client.get(BASE).json()["items"][0]["changed"]
    assert client.post(f"{BACKUPS}/{key}/drill").status_code == 409
    assert preview(client)["skipped"] == 1
    assert foreign.read_bytes() == b"secret"


def test_catalog_link_rejected_without_touching_other_file(site, tmp_path):
    client, _, root = site
    root.mkdir()
    foreign = tmp_path / "private-catalog"
    foreign.write_bytes(b"unrelated")
    os.link(foreign, root / "catalog.sqlite3")
    assert client.post(BACKUPS).status_code == 409
    assert foreign.read_bytes() == b"unrelated"


def test_pg_offline_never_runs_a_command_or_returns_credentials(site, monkeypatch):
    client, _, root = site
    monkeypatch.setattr(store, "database_url", lambda: "postgresql://secret:password@internal/db")

    def offline(**kwargs):
        raise OSError("secret:password@internal")

    monkeypatch.setattr(store, "session_scope", offline)
    summary = client.get(BASE)
    assert summary.json()["engine"] == "postgresql" and not summary.json()["online"]
    assert all(word not in summary.text for word in ("secret", "password", "internal"))
    assert client.post(BACKUPS).status_code == 409 and not root.exists()

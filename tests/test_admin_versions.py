"""Operator tests use private temporary trees, synthetic ZIPs and a disposable SQLite file."""
import hashlib
import importlib.util
import json
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException, Request, Response

from data_dog import __version__
from data_dog.service import admin_versions as versions
from data_dog.service.routes import admin_versions as routes

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def site(tmp_path, monkeypatch):
    database = tmp_path / "local.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE demo (id integer)")
        connection.execute("INSERT INTO demo VALUES (1)")
    connection.close()
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{database.as_posix()}")
    monkeypatch.setenv("DD_ADMIN_DIR", str(tmp_path))
    monkeypatch.setenv("DD_ADMIN_TENANT", "demo")
    monkeypatch.setenv("DD_PROJECT_ROOT", str(ROOT))
    monkeypatch.setenv("DD_AUTO_MIGRATE", "0")
    return database


@pytest.fixture
def release(tmp_path, site):
    spec = importlib.util.spec_from_file_location("release_admin", ROOT / "tools/release_admin.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    root = tmp_path / "releases"
    root.mkdir()
    tool.SOURCE = tmp_path / "running"
    tool.SOURCE.mkdir()
    assert tool.main(["--root", str(root), "init"]) == 0
    return tool, root


def archive(tmp_path, version, extra=None):
    path = tmp_path / f"v{version}.zip"
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("src/data_dog/__init__.py", f'__version__ = "{version}"\n')
        package.writestr("src/data_dog/service/__main__.py", "raise AssertionError()")
        package.writestr("web/package.json", json.dumps({"version": version}))
        package.writestr("alembic.ini", "[alembic]")
        package.writestr("alembic/versions/one.py", "revision = 'one'")
        if extra is not None:
            package.writestr(extra, "forbidden")
    return str(path), hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(release, *args):
    tool, root = release
    return tool.main(["--root", str(root), *args])


def stage(release, tmp_path, version):
    path, sha = archive(tmp_path, version)
    assert invoke(release, "stage", "--version", version, "--archive", path, "--sha256", sha) == 0


def test_sqlite_backup_selection_rollback_and_audit(release, site, tmp_path, capsys):
    _, root = release
    stage(release, tmp_path, "1.0.0")
    stage(release, tmp_path, "1.1.0")
    assert invoke(release, "backup", "--sqlite", str(site)) == 0
    sha = capsys.readouterr().out.splitlines()[-1]
    backup = root / "backups" / f"{sha}.sqlite3"
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == sha
    with sqlite3.connect(backup) as connection:
        assert connection.execute("SELECT id FROM demo").fetchone() == (1,)
    connection.close()
    for before, after in [("none", "1.0.0"), ("1.0.0", "1.1.0")]:
        assert invoke(release, "activate", "--version", after, "--expect-current", before,
                      "--backup-sha256", sha) == 0
    assert invoke(release, "current") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "1.1.0"
    summary = versions._release_summary(tmp_path)
    assert (summary["current"], summary["previous"]) == ("1.1.0", "1.0.0")
    assert sha not in json.dumps(summary)
    assert invoke(release, "rollback", "--version", "1.0.0", "--expect-current", "1.0.0") == 1
    assert invoke(release, "rollback", "--version", "1.0.0", "--expect-current", "1.1.0") == 0
    summary = versions._release_summary(tmp_path)
    assert (summary["current"], summary["previous"]) == ("1.0.0", "1.1.0")
    assert summary["actions"][0]["action"] == "rollback"
    assert (root / "versions/1.1.0/web/package.json").is_file()


@pytest.mark.parametrize("extra", ["../escape", "dir/../../outside", "C:/windows", r"..\outside",
                                   "web/PACKAGE.json", ".env", "web/.env.local", "data_dog.db",
                                   "CON.txt", "link"])
def test_untrusted_package_rejected(release, tmp_path, extra):
    if extra == "link":
        extra = zipfile.ZipInfo("symlink")
        extra.external_attr = (stat.S_IFLNK | 0o777) << 16
    path, sha = archive(tmp_path, "1.0.0", extra)
    assert invoke(release, "stage", "--version", "1.0.0", "--archive", path, "--sha256", sha) == 1
    assert not list((release[1] / "versions").iterdir())
    assert not (tmp_path / "outside").exists()


def test_guard_running_code_and_changed_or_missing_files(release, tmp_path, site, capsys):
    tool, root = release
    assert tool.main(["--root", str(tool.SOURCE), "init"]) == 1
    assert tool.main(["--root", ".", "init"]) == 1
    path, sha = archive(tmp_path, "2.0.0")
    assert invoke(release, "verify", "--version", "1.0.0", "--archive", path, "--sha256", sha) == 1
    assert invoke(release, "verify", "--version", "2.0.0", "--archive", path, "--sha256", "0"*64) == 1
    args = ["--version", "2.0.0", "--archive", path, "--sha256", sha]
    assert invoke(release, "verify", *args) == 0
    assert invoke(release, "stage", *args) == 0
    assert invoke(release, "stage", *args) == 1
    activate = ["activate", "--version", "2.0.0", "--expect-current", "none", "--backup-sha256"]
    assert invoke(release, *activate, "0"*64) == 1
    assert invoke(release, "backup", "--sqlite", str(site)) == 0
    evidence = capsys.readouterr().out.splitlines()[-1]
    (root / "versions/2.0.0/web/package.json").write_text("changed")
    assert invoke(release, *activate, evidence) == 1
    assert tool.read_state(root)["current"] is None
    assert str(tmp_path) not in capsys.readouterr().err


def test_concurrent_writer_and_tampered_backup_block_activation(release, site, tmp_path, capsys):
    _, root = release
    stage(release, tmp_path, "2.0.0")
    assert invoke(release, "backup", "--sqlite", str(site)) == 0
    sha = capsys.readouterr().out.splitlines()[-1]
    args = ["activate", "--version", "2.0.0", "--expect-current", "none", "--backup-sha256", sha]
    lock = root / ".release.lock"
    lock.touch()
    assert invoke(release, *args) == 1 and lock.exists()
    lock.unlink()
    (root / "backups" / f"{sha}.sqlite3").write_bytes(b"invalid")
    assert invoke(release, *args) == 1
    assert versions._release_summary(tmp_path)["current"] is None


def request(role="admin", tenant="demo"):
    req = Request({"type": "http", "method": "GET", "path": "/v1/admin/versions",
                   "query_string": b"role=admin&tenant=demo&path=bad", "headers": []})
    req.state.admin = {"username": "user", "role": role, "tenant": tenant}
    return req


def test_read_only_admin_scope_and_real_migration_revision(site, monkeypatch):
    assert [(route.path, route.methods) for route in routes.router.routes] == [
        ("/v1/admin/versions", {"GET"})]
    for user in (request("viewer"), request(tenant="other")):
        with pytest.raises(HTTPException) as error:
            routes.versions(user, Response())
        assert error.value.status_code == 403
    response = Response()
    data = routes.versions(request(), response)
    assert data["app_version"] == __version__
    assert response.headers["Cache-Control"] == "no-store"
    assert data["database"]["status"] == "unversioned"
    target = data["database"]["target"]
    assert target
    with sqlite3.connect(site) as connection:
        connection.execute("CREATE TABLE alembic_version (version_num varchar(64))")
        connection.execute("INSERT INTO alembic_version VALUES (?)", (target,))
    connection.close()
    assert routes.versions(request(), Response())["database"]["status"] == "current"
    with sqlite3.connect(site) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        connection.execute("UPDATE alembic_version SET version_num = 'foreign_revision'")
    connection.close()
    assert routes.versions(request(), Response())["database"]["status"] == "unknown_revision"
    monkeypatch.delenv("DD_ADMIN_TENANT")
    with pytest.raises(HTTPException) as error:
        routes.versions(request(), Response())
    assert error.value.status_code == 404


def test_missing_database_or_corrupt_state_never_exposes_paths(release, tmp_path, monkeypatch):
    db = tmp_path / "private.db"
    monkeypatch.setenv("DD_DATABASE_URL", f"sqlite:///{db.as_posix()}")
    (release[1] / "state.json").write_text('{"current":"private-token"}')
    monkeypatch.setattr(versions, "_migration_outcome", lambda: {"error": "private-token"})
    data = routes.versions(request(), Response())
    assert data["release"]["status"] == "unavailable"
    assert data["database"]["status"] == "missing" and not db.exists()
    assert data["database"]["startup"] == "failed"
    assert "private" not in json.dumps(data)

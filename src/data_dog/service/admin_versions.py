"""Read-only, bounded release metadata and live database revision for site administrators."""
from __future__ import annotations

import json
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

from .. import __version__
from ..storage import db, migrations
from .runtime import _VERSION, _migration_outcome

_VERSION_PATTERN = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")


def _release_summary(directory: Path) -> dict:
    empty: dict[str, object] = {"current": None, "previous": None, "staged": None, "actions": []}
    root = directory / "releases"
    try:
        if not root.exists() and not root.is_symlink():
            return {**empty, "status": "unconfigured"}
        path = root / "state.json"
        for item in (root, path):
            info = item.lstat()
            if item.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError
        if not path.is_file() or info.st_size > 1024 * 1024 or info.st_nlink != 1:
            raise ValueError
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["schema"] != "data_dog.releases.v1" or not isinstance(data["versions"], dict):
            raise ValueError

        def label(value):
            if value is not None and (not _VERSION_PATTERN.fullmatch(value)
                                      or value not in data["versions"]):
                raise ValueError
            return value

        actions = []
        for item in reversed(data["history"][-10:]):
            if item["action"] not in ("init", "stage", "backup", "activate", "rollback"):
                raise ValueError
            if type(item["at"]) is not int or not 0 < item["at"] < 10**11:
                raise ValueError
            actions.append({"action": item["action"], "version": label(item["version"]), "at": item["at"]})
        return {"status": "available", "current": label(data["current"]),
                "previous": label(data["previous"]), "staged": label(data["staged"]),
                "actions": actions}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {**empty, "status": "unavailable"}


def _revision(value):
    if value and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError
    return value or None


def _current_revision(kind, filename):
    if kind == "sqlite" and filename not in (None, "", ":memory:"):
        # The normal application engine enables WAL on connect. Keep this status probe read-only.
        uri = Path(filename).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
            if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
            ).fetchone():
                return None
            rows = connection.execute("SELECT version_num FROM alembic_version LIMIT 2").fetchall()
            if len(rows) > 1:
                raise ValueError
            return _revision(rows[0][0]) if rows else None
    with db.get_engine().connect() as connection:
        return _revision(MigrationContext.configure(connection).get_current_revision())


def _database() -> dict:
    target = None
    current = None
    engine = "unknown"
    state = "unavailable"
    try:
        scripts = ScriptDirectory.from_config(migrations.make_config("sqlite://"))
        target = _revision(scripts.get_current_head())
        url = make_url(db.database_url())
        kind = url.get_backend_name()
        engine = kind if kind in {"sqlite", "postgresql"} else "other"
        # A dashboard read must never initialize a missing SQLite file.
        if kind == "sqlite" and url.database not in (None, "", ":memory:") and not Path(url.database).is_file():
            state = "missing"
        else:
            current = _current_revision(kind, url.database)
            if target:
                if current is None:
                    state = "unversioned"
                elif current == target:
                    state = "current"
                elif any(rev.revision == current for rev in scripts.walk_revisions()):
                    state = "pending"
                else:
                    state = "unknown_revision"
    except Exception:
        # Do not reveal connection strings, SQL, paths or startup exception text.
        state = "unavailable"
    outcome = _migration_outcome()
    startup = "failed" if outcome["error"] else "completed" if outcome["revision"] else "unrecorded"
    return {"engine": engine, "status": state, "revision": current, "target": target,
            "auto_migrate": migrations.auto_migrate_enabled(), "startup": startup}


def snapshot(directory: Path) -> dict:
    release = _release_summary(directory)
    database = _database()
    checks = [
        {"item": "application", "state": "pass" if _VERSION == __version__ else "blocked"},
        {"item": "migration", "state": "pass" if database["status"] == "current"
         and database["startup"] != "failed" else "blocked"},
        {"item": "selection", "state": "pass" if release["status"] == "available"
         and release["current"] == __version__ else "review"},
        {"item": "package", "state": "review" if release["staged"] else "missing"},
        {"item": "backup", "state": "review"},
    ]
    return {"app_version": __version__, "api_version": _VERSION, "database": database,
            "release": release, "checks": checks}

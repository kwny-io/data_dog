"""Site-local backup catalog and read-only inventory. No restore-to-live or download API."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from ..storage.db import database_url, session_scope
from ..storage.models import Base

_ID = re.compile(r"[0-9a-f]{32}")
_TABLES = ("fleet_devices", "telemetry_events", "fleet_minutes", "alerts",
           "fleet_orders", "investigation_run_log")
_CATALOG_ID = 0x44444231
_SIDECARS = ("-journal", "-shm", "-wal")
_SHARED = "检测到其他租户或未识别的数据表，已停用整库操作"
_UNSAFE = "存储位置不符合安全要求，请检查独立目录和文件类型"
_BAD = "备份缺失、已变更或完整性校验失败"
_STALE = "预览已过期或备份状态已变化，请重新预览"


def _directory(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise HTTPException(503, _UNSAFE)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or _reparse(info):
            raise HTTPException(503, _UNSAFE)


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _file(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _reparse(info):
        raise HTTPException(409, _UNSAFE)
    return info


def _optional(path: Path) -> os.stat_result | None:
    try:
        return _file(path)
    except FileNotFoundError:
        return None


def _sidecars(path: Path, *, sealed: bool = False) -> int:
    total = 0
    for suffix in _SIDECARS:
        info = _optional(path.with_name(path.name + suffix))
        if info is not None:
            if sealed:
                raise HTTPException(409, _BAD)
            total += info.st_size
    return total


def _open(path: Path, mode: str) -> sqlite3.Connection:
    _file(path)
    conn = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def _create_empty(path: Path) -> None:
    _sidecars(path, sealed=True)
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


@contextmanager
def _catalog(root: Path) -> Iterator[sqlite3.Connection]:
    # A private catalog, not a directory scan, determines ownership. Its write
    # transaction serializes preview, publication, drill and cleanup across workers.
    path = root / "catalog.sqlite3"
    new = _optional(path) is None
    if new:
        _create_empty(path)
    _sidecars(path)
    with closing(_open(path, "rw")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if new:
            db.execute(f"PRAGMA application_id={_CATALOG_ID}")
            db.execute("""CREATE TABLE snapshots(
                id TEXT PRIMARY KEY, tenant TEXT, created REAL, size INTEGER,
                identity TEXT, digest TEXT, counts TEXT, verified REAL, drilled REAL)""")
            db.execute("""CREATE TABLE previews(
                id TEXT PRIMARY KEY, tenant TEXT, actor TEXT, expires REAL, days INTEGER, plan TEXT)""")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
        elif db.execute("PRAGMA application_id").fetchone()[0] != _CATALOG_ID:
            raise HTTPException(503, _UNSAFE)
        yield db


def _business_counts(db: sqlite3.Connection, tenant: str) -> tuple[dict[str, int], bool]:
    names = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    # Only query table names declared by this application. RLS is not available on SQLite.
    known = Base.metadata.tables
    single = not (names - set(known) - {"alembic_version"})
    for name in names.intersection(known):
        if "tenant_id" not in known[name].c:
            continue
        system = " AND tenant_id != '-'" if name == "audit_log" else ""
        if db.execute(f'SELECT 1 FROM "{name}" WHERE tenant_id IS NULL OR '
                      f'(tenant_id != ?{system}) LIMIT 1', (tenant,)).fetchone():
            single = False
            break
    counts = {name: db.execute(f'SELECT COUNT(*) FROM "{name}" WHERE tenant_id=?',
                               (tenant,)).fetchone()[0] for name in _TABLES if name in names}
    return counts, single and len(counts) == len(_TABLES)


def _validate(db: sqlite3.Connection, tenant: str) -> dict[str, int]:
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise HTTPException(409, _BAD)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise HTTPException(409, _BAD)
    counts, single = _business_counts(db, tenant)
    if not single:
        raise HTTPException(409, _SHARED)
    return counts


def _hash(path: Path) -> str:
    original = _file(path)
    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(original, os.fstat(stream.fileno())):
            raise HTTPException(409, _BAD)
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _identity(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}"


def _snapshot(root: Path, key: str) -> Path:
    if not isinstance(key, str) or not _ID.fullmatch(key):
        raise HTTPException(422, "备份编号无效")
    return root / f"dd-{key}.sqlite3"


@contextmanager
def _copy(source: Path, target: Path, tenant: str, *, drill: bool) -> Iterator[dict[str, int]]:
    """Publish only a closed, consistent snapshot. Drills always remove their scratch database."""
    deadline = time.monotonic() + 180

    def progress(_status: int, _left: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise HTTPException(503, "数据库繁忙，复制超时，请稍后重试")

    _create_empty(target)
    original = _file(target)
    keep = False
    try:
        with closing(_open(source, "ro&immutable=1" if drill else "ro")) as src, \
                closing(_open(target, "rw")) as dest:
            src.backup(dest, pages=256, progress=progress, sleep=0.05)
            # A snapshot of a WAL database must be usable as a single file.
            if dest.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise HTTPException(409, _BAD)
            counts = _validate(dest, tenant)
        _sidecars(target, sealed=True)
        if not os.path.samestat(original, _file(target)):
            raise HTTPException(409, _BAD)
        yield counts
        keep = not drill
    finally:
        if not keep and os.path.samestat(original, _file(target)):
            target.unlink()


def _matching(root: Path, row: sqlite3.Row) -> Path:
    path = _snapshot(root, row["id"])
    info = _file(path)
    if info.st_size != row["size"] or _identity(info) != row["identity"]:
        raise HTTPException(409, _BAD)
    _sidecars(path, sealed=True)
    return path


def _verify(root: Path, row: sqlite3.Row, tenant: str) -> Path:
    path = _matching(root, row)
    if _hash(path) != row["digest"]:
        raise HTTPException(409, _BAD)
    with closing(_open(path, "ro&immutable=1")) as backup:
        if _validate(backup, tenant) != json.loads(row["counts"]):
            raise HTTPException(409, _BAD)
    return _matching(root, row)


def _rows(db: sqlite3.Connection, tenant: str) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM snapshots WHERE tenant=? ORDER BY created DESC, rowid DESC",
                      (tenant,)).fetchall()


def _summary(root: Path, row: sqlite3.Row) -> dict[str, Any]:
    try:
        _matching(root, row)
        changed = False
    except (HTTPException, OSError):
        changed = True
    return {"id": row["id"], "created_at": row["created"], "bytes": row["size"],
            "changed": changed, "verified_at": row["verified"], "drilled_at": row["drilled"]}


def _list(root: Path, tenant: str) -> list[dict[str, Any]]:
    path = root / "catalog.sqlite3"
    if _optional(path) is None:
        return []
    _sidecars(path)
    with closing(_open(path, "ro")) as db:
        if db.execute("PRAGMA application_id").fetchone()[0] != _CATALOG_ID:
            raise HTTPException(503, _UNSAFE)
        return [_summary(root, row) for row in _rows(db, tenant)]


def _plan(db: sqlite3.Connection, root: Path, tenant: str, days: int) -> dict[str, Any]:
    cutoff = time.time() - days * 86400
    keep = None
    candidates = []
    skipped = total = 0
    for row in _rows(db, tenant):
        try:
            _verify(root, row, tenant)
        except (OSError, HTTPException, sqlite3.Error, ValueError):
            skipped += 1
            continue
        if keep is None:
            keep = row["id"]
        elif row["created"] < cutoff:
            candidates.append(row["id"])
            total += row["size"]
    return {"days": days, "protected_id": keep, "ids": candidates, "bytes": total, "skipped": skipped}


def _postgres(tenant: str) -> dict[str, Any]:
    result: dict[str, Any] = {"engine": "postgresql", "online": False, "items": [],
                              "counts": {}, "database_bytes": None, "free_bytes": None,
                              "reason": "请使用二期 PostgreSQL 备份工具和隔离演练机。"}
    try:
        with session_scope(tenant_id=tenant) as session:
            counts = {}
            for name in _TABLES:
                table = Base.metadata.tables[name]
                counts[name] = session.scalar(select(func.count()).where(table.c.tenant_id == tenant))
            size = session.scalar(text("SELECT pg_database_size(current_database())"))
        result.update(database_bytes=size, counts=counts)
    except Exception:
        result["reason"] = "无法读取 PostgreSQL 统计，请检查连接与权限。备份须在运维机执行。"
    return result


def manage(tenant: str, actor: str, action: str, body: dict[str, Any],
           key: str = "") -> dict[str, Any]:
    """All filesystem locations come from trusted server configuration or generated IDs."""
    admin = Path(os.environ["DD_ADMIN_DIR"])
    _directory(admin)
    url = make_url(database_url())
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:" \
            or url.database.startswith("file:"):
        if action != "overview":
            raise HTTPException(409, "当前数据库不支持在线文件操作")
        if url.get_backend_name() == "postgresql":
            return _postgres(tenant)
        return {"engine": "other", "online": False, "items": [], "counts": {},
                "database_bytes": None, "free_bytes": None, "reason": "需要本地 SQLite 文件库。"}

    root = admin / "backups"
    source = Path(url.database).absolute()
    if source.is_relative_to(root):
        raise HTTPException(503, _UNSAFE)
    _directory(source.parent)
    info = _file(source)
    size = info.st_size + _sidecars(source)
    with closing(_open(source, "ro")) as db:
        db.execute("BEGIN")
        counts, single = _business_counts(db, tenant)
    if not single:
        if action != "overview":
            raise HTTPException(409, _SHARED)
        return {"engine": "sqlite", "online": False, "counts": counts, "items": [],
                "database_bytes": None, "free_bytes": None, "reason": _SHARED}

    if action != "overview":
        root.mkdir(mode=0o700, exist_ok=True)
    if os.path.lexists(root):
        _directory(root)
        if os.name != "nt" and root.stat().st_mode & 0o022:
            raise HTTPException(503, _UNSAFE)
    if action == "overview":
        return {"engine": "sqlite", "online": True, "counts": counts, "items": _list(root, tenant),
                "database_bytes": size, "free_bytes": shutil.disk_usage(root if root.exists() else admin).free,
                "reason": ""}
    with _catalog(root) as catalog:
        if action == "create":
            key = uuid.uuid4().hex
            path = _snapshot(root, key)
            with _copy(source, path, tenant, drill=False) as snapshot_counts:
                digest = _hash(path)
                info = _file(path)
                now = time.time()
                catalog.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?,?,NULL)",
                                (key, tenant, now, info.st_size, _identity(info), digest,
                                 json.dumps(snapshot_counts), now))
                return {"id": key, "counts": snapshot_counts, "bytes": info.st_size}
        if action in ("verify", "drill"):
            _snapshot(root, key)
            row = catalog.execute("SELECT * FROM snapshots WHERE tenant=? AND id=?",
                                  (tenant, key)).fetchone()
            if row is None:
                raise HTTPException(404, "备份不存在")
            try:
                path = _verify(root, row, tenant)
            except (OSError, sqlite3.Error, ValueError):
                raise HTTPException(409, _BAD) from None
            if action == "drill":
                scratch = root / f"drill-{uuid.uuid4().hex}.sqlite3"
                with _copy(path, scratch, tenant, drill=True) as restored:
                    if restored != json.loads(row["counts"]):
                        raise HTTPException(409, _BAD)
                catalog.execute("UPDATE snapshots SET drilled=? WHERE id=?", (time.time(), key))
            catalog.execute("UPDATE snapshots SET verified=? WHERE id=?", (time.time(), key))
            return {"id": key, "counts": json.loads(row["counts"]), "verified": True,
                    "drilled": action == "drill"}
        if action == "preview":
            days = body.get("days")
            if set(body) != {"days"} or type(days) is not int or not 1 <= days <= 3650:
                raise HTTPException(422, "保留天数须为 1 至 3650 的整数")
            plan = _plan(catalog, root, tenant, days)
            new_preview_id, now = uuid.uuid4().hex, time.time()
            catalog.execute("DELETE FROM previews WHERE expires<=? OR (tenant=? AND actor=?)",
                            (now, tenant, actor))
            catalog.execute("INSERT INTO previews VALUES (?,?,?,?,?,?)",
                            (new_preview_id, tenant, actor, now + 300, days, json.dumps(plan)))
            return {**plan, "preview_id": new_preview_id, "expires_at": now + 300}
        if action == "cleanup":
            preview_id = body.get("preview_id")
            if set(body) != {"preview_id", "confirm"} or body.get("confirm") != "确认清理" \
                    or not isinstance(preview_id, str) or not _ID.fullmatch(preview_id):
                raise HTTPException(422, "请先预览并输入确认清理")
            preview = catalog.execute(
                "SELECT * FROM previews WHERE id=? AND tenant=? AND actor=? AND expires>?",
                (preview_id, tenant, actor, time.time())).fetchone()
            if preview is None:
                raise HTTPException(409, _STALE)
            plan = _plan(catalog, root, tenant, preview["days"])
            if plan != json.loads(preview["plan"]) or time.time() >= preview["expires"]:
                raise HTTPException(409, _STALE)
            # Recheck identities immediately before unlinking. The preview never
            # supplies filenames, and no cleanup runs without a valid survivor.
            _directory(root)
            owned = {row["id"]: row for row in _rows(catalog, tenant)}
            if plan["ids"]:
                _matching(root, owned[plan["protected_id"]])
            for backup_id in plan["ids"]:
                _matching(root, owned[backup_id]).unlink()
                catalog.execute("DELETE FROM snapshots WHERE id=?", (backup_id,))
            catalog.execute("DELETE FROM previews WHERE id=?", (preview_id,))
            return {"removed": len(plan["ids"]), "bytes": plan["bytes"], "days": plan["days"]}
        raise HTTPException(404, "操作不存在")

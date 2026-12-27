"""Local accounts for one explicitly configured site, separate from telemetry storage."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

ROLES = ("admin", "device", "dispatcher", "technician", "reviewer", "viewer")
SESSION_SECONDS = 8 * 3600
_WINDOW_SECONDS = 300
_ATTEMPTS = 5
_ITERATIONS = 600_000
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS site (singleton INTEGER PRIMARY KEY CHECK(singleton=1), tenant TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    role TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    salt BLOB NOT NULL, password_hash BLOB NOT NULL, iterations INTEGER NOT NULL,
    created_at INTEGER NOT NULL, last_login_at INTEGER,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
    digest BLOB PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username),
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(username);
CREATE TABLE IF NOT EXISTS failures (
    handle BLOB PRIMARY KEY, started_at INTEGER NOT NULL, attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS account_audit (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL
);
"""


class AccountError(Exception):
    """Only fixed, public error codes cross the HTTP and CLI boundaries."""

    def __init__(self, reason: str, status: int = 422, retry_after: int = 0):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.retry_after = retry_after


def site_tenant() -> str:
    return os.getenv("DD_ADMIN_TENANT", "").strip()


@contextmanager
def _database(tenant: str, *, write: bool = False, setup: bool = False):
    root = Path(os.getenv("DD_ADMIN_DIR", "").strip())
    if not tenant or tenant != site_tenant() or not root.is_absolute():
        raise AccountError("site_unavailable", 503)
    path = root / "admin-users.sqlite3"
    try:
        if setup:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not root.is_symlink() and not path.is_symlink() and not path.exists():
                path.touch(mode=0o600, exist_ok=True)
        if root.is_symlink() or path.is_symlink() or not path.is_file():
            raise AccountError("site_unavailable", 503)
        # mode=rw never recreates a missing store during an ordinary request.
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if setup:
                    db.executescript(_SCHEMA)
                    db.execute("INSERT OR IGNORE INTO site VALUES(1, ?)", (tenant,))
                else:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                site = db.execute("SELECT tenant FROM site WHERE singleton=1").fetchone()
                if not site or site["tenant"] != tenant:
                    raise AccountError("site_unavailable", 503)
                yield db
    except (sqlite3.Error, OSError, UnicodeError, ValueError) as exc:
        raise AccountError("site_unavailable", 503) from exc


def _name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or ".." in value:
        raise AccountError("invalid_username")
    return value


def _password_bytes(password: str, *, new: bool = False) -> bytes:
    if not isinstance(password, str) or len(password) > 128:
        raise AccountError("invalid_password")
    if new and (len(password) < 12 or not password.strip()):
        raise AccountError("invalid_password")
    try:
        return password.encode("utf-8")
    except UnicodeError as exc:
        raise AccountError("invalid_password") from exc


def _derive(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, iterations)


def _new_secret(password: str) -> tuple[bytes, bytes, int]:
    salt = secrets.token_bytes(16)
    return salt, _derive(_password_bytes(password, new=True), salt, _ITERATIONS), _ITERATIONS


def _audit(db, actor: str, action: str, target: str, detail: str = "") -> None:
    db.execute(
        "INSERT INTO account_audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
        (int(time.time()), actor, action, target, detail),
    )


def _insert(db, username: str, role: str, password: str) -> None:
    _name(username)
    if role not in ROLES:
        raise AccountError("invalid_role")
    if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        raise AccountError("username_exists", 409)
    db.execute(
        "INSERT INTO users(username,role,salt,password_hash,iterations,created_at) VALUES(?,?,?,?,?,?)",
        (username, role, *_new_secret(password), int(time.time())),
    )


def create_initial_admin(tenant: str, username: str, password: str) -> dict:
    with _database(tenant, setup=True) as db:
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise AccountError("already_initialized", 409)
        _insert(db, username, "admin", password)
        _audit(db, username, "initialize", username)
    return {"username": username, "role": "admin"}


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("ascii")).digest()


def login(tenant: str, username: str, password: str) -> tuple[dict, str]:
    handle = _digest(_name(username).lower())
    supplied = _password_bytes(password)
    # Check and update throttling under the same writer lock. A concurrent reset
    # cannot invalidate the checked password and then leave a new session behind.
    with _database(tenant, write=True) as db:
        now = int(time.time())
        db.execute("DELETE FROM failures WHERE started_at<=?", (now - _WINDOW_SECONDS,))
        for key, limit in ((handle, _ATTEMPTS), (b"site", 100)):
            row = db.execute("SELECT * FROM failures WHERE handle=?", (key,)).fetchone()
            if row and row["attempts"] >= limit:
                raise AccountError("rate_limited", 429, row["started_at"] + _WINDOW_SECONDS - now)

        account = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        # Unknown and disabled accounts receive the same work and public response.
        salt = account["salt"] if account else bytes(16)
        expected = account["password_hash"] if account else bytes(32)
        attempt = _derive(supplied, salt, account["iterations"] if account else _ITERATIONS)
        if (
            hmac.compare_digest(attempt, expected)
            and account
            and account["enabled"]
            and account["role"] in ROLES
        ):
            name = account["username"]
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM failures WHERE handle=?", (handle,))
            db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)", (_digest(token), name, now + SESSION_SECONDS)
            )
            db.execute("UPDATE users SET last_login_at=? WHERE username=?", (now, name))
            _audit(db, name, "login", name)
            return {"username": name, "role": account["role"]}, token
        db.executemany(
            "INSERT INTO failures VALUES(?,?,1) ON CONFLICT(handle) DO UPDATE SET attempts=attempts+1",
            [(handle, now), (b"site", now)],
        )
        _audit(db, "—", "login_failed", account["username"] if account else "—")
    # Commit the failure counters before returning a denial.
    raise AccountError("invalid_credentials", 401)


def authenticate_session(tenant: str, token: str) -> dict | None:
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        return None
    try:
        with _database(tenant) as db:
            row = db.execute(
                "SELECT u.username,u.role FROM sessions s JOIN users u ON u.username=s.username "
                "WHERE s.digest=? AND s.expires_at>? AND u.enabled=1",
                (_digest(token), int(time.time())),
            ).fetchone()
            if row and row["role"] in ROLES:
                return {**dict(row), "tenant": tenant}
    except AccountError:
        return None
    return None


def list_members(tenant: str) -> dict[str, str]:
    try:
        with _database(tenant) as db:
            return {
                name: role
                for name, role in db.execute("SELECT username,role FROM users WHERE enabled=1")
                if role in ROLES
            }
    except AccountError:
        return {}


def logout(tenant: str, username: str, token: str) -> None:
    if not _TOKEN.fullmatch(token):
        raise AccountError("session_required", 401)
    with _database(tenant, write=True) as db:
        result = db.execute(
            "DELETE FROM sessions WHERE digest=? AND username=?", (_digest(token), username)
        )
        if not result.rowcount:
            raise AccountError("session_required", 401)
        _audit(db, username, "logout", username)


def _admin(db, actor: str) -> None:
    if not db.execute(
        "SELECT 1 FROM users WHERE username=? AND enabled=1 AND role='admin'", (actor,)
    ).fetchone():
        raise AccountError("admin_required", 403)


def list_users(tenant: str, actor: str) -> dict:
    with _database(tenant) as db:
        _admin(db, actor)
        rows = db.execute(
            "SELECT username,role,enabled,revision,created_at,last_login_at,"
            "(SELECT COUNT(*) FROM sessions WHERE username=u.username AND expires_at>?) AS active_sessions "
            "FROM users u ORDER BY username",
            (int(time.time()),),
        )
        users = [{**dict(row), "enabled": bool(row["enabled"])} for row in rows]
        audit = db.execute("SELECT * FROM account_audit ORDER BY id DESC LIMIT 50")
        return {"users": users, "actor": actor, "audit": [dict(row) for row in audit]}


def create_user(tenant: str, actor: str, username: str, role: str, password: str) -> None:
    with _database(tenant, write=True) as db:
        _admin(db, actor)
        _insert(db, username, role, password)
        _audit(db, actor, "create", username, role)


def change_user(tenant: str, actor: str, username: str, changes: dict) -> None:
    """Apply a single account change, audit it and invalidate all prior sessions."""
    _name(username)
    fields = set(changes) - {"revision"}
    if fields not in ({"password"}, {"revoke"}, {"role"}, {"enabled"}, {"role", "enabled"}):
        raise AccountError("invalid_input")
    with _database(tenant, write=True) as db:
        _admin(db, actor)
        row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            raise AccountError("user_not_found", 404)
        name = row["username"]
        revision = changes.get("revision", row["revision"])
        if type(revision) is not int or revision != row["revision"]:
            raise AccountError("version_conflict", 409)
        if "password" in fields:
            db.execute(
                "UPDATE users SET salt=?,password_hash=?,iterations=? WHERE username=?",
                (*_new_secret(changes["password"]), name),
            )
            db.execute("DELETE FROM failures WHERE handle=?", (_digest(name.lower()),))
            _audit(db, actor, "reset_password", name)
        elif "revoke" in fields:
            if changes["revoke"] is not True:
                raise AccountError("invalid_input")
            _audit(db, actor, "revoke", name)
        else:
            role = changes.get("role", row["role"])
            enabled = changes.get("enabled", bool(row["enabled"]))
            if role not in ROLES or type(enabled) is not bool:
                raise AccountError("invalid_input")
            if role == row["role"] and enabled == bool(row["enabled"]):
                return
            db.execute("UPDATE users SET role=?, enabled=? WHERE username=?", (role, enabled, name))
            if not db.execute("SELECT 1 FROM users WHERE role='admin' AND enabled=1").fetchone():
                raise AccountError("last_admin", 409)
            if role != row["role"]:
                _audit(db, actor, "role", name, role)
            if enabled != bool(row["enabled"]):
                _audit(db, actor, "enable" if enabled else "disable", name)
        db.execute("UPDATE users SET revision=revision+1 WHERE username=?", (name,))
        db.execute("DELETE FROM sessions WHERE username=?", (name,))

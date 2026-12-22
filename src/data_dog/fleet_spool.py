"""Single-process, crash-safe event spool for a tenant and a stable edge node."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_MAX_EVENT = 256 * 1024


@dataclass(frozen=True)
class Pending:
    ids: list[int]
    events: list[dict[str, Any]]
    attempts: int
    replayed: bool


def _directory() -> Path:
    configured = os.getenv("DD_FLEET_SPOOL_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    state = os.getenv("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME")
    return (Path(state) if state else Path.home() / ".local" / "state") / "data_dog" / "spool"


def _scope(tenant: str, stable_id: str) -> str:
    return hashlib.sha256(json.dumps([tenant, stable_id]).encode()).hexdigest()


class FleetSpool:
    """The capture thread and uploader share one connection, never a network transaction."""

    def __init__(self, tenant: str, stable_id: str):
        self.tenant = tenant
        self.stable_id = stable_id
        scope = _scope(tenant, stable_id)
        directory = _directory() / scope
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.limit = max(1, int(os.getenv("DD_FLEET_SPOOL_MIB", "512"))) * 1024 * 1024
        self._lock = threading.Lock()
        self.path = directory / "queue.sqlite3"
        self._db = sqlite3.connect(self.path, timeout=1, check_same_thread=False)
        if self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='mirror_snapshot'"
        ).fetchone():
            self._db.close()
            raise ValueError("镜像仅用于只读交接，请配置独立的本机队列目录")
        # Exclusive mode prevents two concurrent uploaders using one logical node ID.
        self._db.execute("PRAGMA locking_mode=EXCLUSIVE")
        self._db.execute("PRAGMA journal_mode=DELETE")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS spool_identity (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                scope TEXT NOT NULL, generation TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS handoff_progress (
                scope TEXT NOT NULL, generation TEXT NOT NULL,
                device TEXT NOT NULL, revision INTEGER NOT NULL, through INTEGER NOT NULL,
                PRIMARY KEY(scope,generation,device,revision)
            );
            CREATE TABLE IF NOT EXISTS queue (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                device TEXT NOT NULL, revision INTEGER NOT NULL,
                received REAL NOT NULL, payload BLOB NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS queue_head ON queue(device, reason, seq);
            CREATE INDEX IF NOT EXISTS queue_oldest ON queue(seq) WHERE reason = '';
            CREATE INDEX IF NOT EXISTS queue_dead ON queue(seq) WHERE reason != '';
            CREATE TABLE IF NOT EXISTS counters (
                device TEXT NOT NULL, revision INTEGER NOT NULL, isolated INTEGER NOT NULL,
                records INTEGER NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0,
                charged INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(device, revision, isolated)
            );
            CREATE TRIGGER IF NOT EXISTS on_enqueue AFTER INSERT ON queue BEGIN
                INSERT INTO counters VALUES(NEW.device, NEW.revision, 0, 1,
                    length(NEW.payload), max(256,length(NEW.payload)))
                ON CONFLICT(device,revision,isolated) DO UPDATE SET
                    records=records+1, bytes=bytes+excluded.bytes, charged=charged+excluded.charged;
            END;
            CREATE TRIGGER IF NOT EXISTS on_isolate AFTER UPDATE OF reason ON queue
            WHEN NEW.reason != '' AND OLD.reason = '' BEGIN
                UPDATE counters SET records=records-1, bytes=bytes-length(NEW.payload),
                    charged=charged-max(256,length(NEW.payload))
                    WHERE device=NEW.device AND revision=NEW.revision AND isolated=0;
                INSERT INTO counters VALUES(NEW.device, NEW.revision, 1, 1,
                    length(NEW.payload),max(256,length(NEW.payload)))
                ON CONFLICT(device,revision,isolated) DO UPDATE SET
                    records=records+1, bytes=bytes+excluded.bytes, charged=charged+excluded.charged;
            END;
            CREATE TRIGGER IF NOT EXISTS on_dequeue AFTER DELETE ON queue BEGIN
                UPDATE counters SET records=records-1, bytes=bytes-length(OLD.payload),
                    charged=charged-max(256,length(OLD.payload))
                    WHERE device=OLD.device AND revision=OLD.revision AND isolated=(OLD.reason!='');
            END;
        """)
        # Acquire the process lock even for an existing, empty queue.
        with self._db:
            self._db.execute("BEGIN EXCLUSIVE")
            self._db.execute(
                "INSERT OR IGNORE INTO spool_identity VALUES(1,?,lower(hex(randomblob(16))))",
                (scope,))
            if self._db.execute("SELECT scope FROM spool_identity").fetchone()[0] != scope:
                raise ValueError("队列身份与租户或节点不匹配")
            self._previous = self._last()
        self.evicted = 0

    def _last(self) -> int:
        return self._db.execute("SELECT coalesce(max(seq),0) FROM queue").fetchone()[0]

    def _usage(self) -> int:
        return self._db.execute("SELECT coalesce(sum(charged),0) FROM counters").fetchone()[0]

    def snapshot(self, local: sqlite3.Connection) -> tuple[str, int, float]:
        """Hold the spool mutex only during a local SQLite backup, never remote I/O."""
        with self._lock:
            with self._db:
                self._db.execute(
                    "CREATE TABLE IF NOT EXISTS mirror_sequence "
                    "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), seq INTEGER NOT NULL)")
                self._db.execute("INSERT OR IGNORE INTO mirror_sequence VALUES(1,0)")
                self._db.execute("UPDATE mirror_sequence SET seq=seq+1")
            generation, sequence = self._db.execute(
                "SELECT generation,seq FROM spool_identity CROSS JOIN mirror_sequence"
            ).fetchone()
            captured = time.time()
            self._db.backup(local)
        return generation, sequence, captured

    def turn(self) -> tuple[int, int]:
        """Freeze the cutoff between live samples and previous uploads."""
        with self._lock:
            before = self._previous
            self._previous = self._last()
            return before, self._previous

    def append(self, key: str, revision: int, events: list[dict[str, Any]]) -> int:
        """Commit whole records, never overwrite unacknowledged entries. Return drops."""
        received = time.time()
        records = []
        for event in events:
            try:
                data = json.dumps(event, separators=(",", ":"), allow_nan=False).encode()
            except (ValueError, TypeError, RecursionError):
                continue
            if len(data) <= _MAX_EVENT:
                records.append(data)
        with self._lock:
            remaining = self.limit - self._usage()
            selected = []
            for data in records:
                size = max(256, len(data))
                if size > remaining:
                    continue
                selected.append((key, revision, received, data))
                remaining -= size
            with self._db:
                self._db.executemany(
                    "INSERT INTO queue(device,revision,received,payload) VALUES(?,?,?,?)", selected)
        return len(events) - len(selected)

    def pending_devices(self) -> list[tuple[str, int]]:
        with self._lock:
            return self._db.execute(
                "SELECT device,revision FROM counters WHERE isolated=0 AND records>0").fetchall()

    def receive(self, source: sqlite3.Connection, identity: tuple[str, str],
                key: str, revision: int, serial: str, limit: int,
                lease_until: float) -> tuple[int, int, bool]:
        """Atomically copy an ordered prefix and its checkpoint. Only sync imports."""
        params = (*identity, key, revision)
        with self._lock:
            mark = self._db.execute(
                "SELECT through FROM handoff_progress WHERE scope=? AND generation=? "
                "AND device=? AND revision=?", params).fetchone()
        cursor = mark[0] if mark else 0
        # Never hold the capture thread's lock while reading a different volume.
        rows = source.execute(
            "SELECT seq,received,substr(payload,1,?) FROM queue "
            "WHERE device=? AND revision=? AND reason='' AND seq>? ORDER BY seq LIMIT ?",
            (_MAX_EVENT + 1, key, revision, cursor, limit)).fetchall()
        if not rows:
            return 0, 0, False
        copied = skipped = 0
        with self._lock, self._db:
            # Keep half the quota available for current telemetry.
            remaining = self.limit // 2 - self._usage()
            for seq, received, body in rows:
                if not self._matches(body, received, key, serial):
                    skipped += 1
                else:
                    size = max(256, len(body))
                    if size > remaining:
                        break
                    # attempts>0 keeps even freshly copied records on the replay lane.
                    self._db.execute(
                        "INSERT INTO queue(device,revision,received,payload,attempts) "
                        "VALUES(?,?,?,?,1)", (key, revision, received, body))
                    remaining -= size
                    copied += 1
                cursor = seq
            if copied or skipped:
                self._db.execute(
                    "INSERT OR REPLACE INTO handoff_progress VALUES(?,?,?,?,?)",
                    (*params, cursor))
                if time.time() >= lease_until:
                    raise TimeoutError("交接时租约已到期")
        return copied, skipped, copied + skipped < len(rows)

    def _matches(self, body: bytes, received: float, key: str, serial: str) -> bool:
        if (not isinstance(body, bytes) or len(body) > _MAX_EVENT
                or not isinstance(received, (int, float)) or received <= 0
                or not math.isfinite(received)):
            return False
        try:
            event = json.loads(body)
        except (ValueError, RecursionError):
            return False
        return (isinstance(event, dict)
                and event.get("tenant_id", self.tenant) == self.tenant
                and event.get("device_sn") in (None, "", key, serial)
                and event.get("device_id", key) == key
                and isinstance(event.get("event_id"), str)
                and 0 < len(event["event_id"]) <= 80)

    def quarantine_stale(self, key: str, revision: int) -> int:
        """Never reinterpret old payloads under a new binding."""
        with self._lock, self._db:
            return self._db.execute(
                "UPDATE queue SET reason='revision_changed' "
                "WHERE device=? AND revision=? AND reason=''", (key, revision)).rowcount

    def head(self, key: str, revision: int, limit: int, *, after: int = 0,
             through: int = 2**63 - 1, live: bool = False) -> Pending | None:
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT seq,received,payload,attempts,retry_at FROM queue "
                "WHERE device=? AND revision=? AND reason='' AND seq>? AND seq<=? "
                "AND received>=? " + ("AND attempts=0 " if live else "") + "ORDER BY seq LIMIT ?",
                (key, revision, after, through, now - 2 if live else 0, limit)).fetchall()
        if not rows or rows[0][4] > now:
            return None
        ids, events = [], []
        seen: set[str] = set()
        for seq, _, body, attempts, retry_at in rows:
            if retry_at > now or (live and attempts):
                break
            event = json.loads(body)
            eid = event.get("event_id")
            if isinstance(eid, str):
                if eid in seen:
                    break  # retry under its own transaction, allowing server-side dedup
                seen.add(eid)
            ids.append(seq)
            events.append(event)
        return Pending(ids, events, rows[0][3], not live) if ids else None

    def ack(self, pending: Pending) -> None:
        """Only called after the remote commit (or a confirmed duplicate)."""
        with self._lock, self._db:
            self._db.executemany("DELETE FROM queue WHERE seq=?", [(i,) for i in pending.ids])

    def defer(self, pending: Pending, reason: str = "") -> None:
        with self._lock, self._db:
            # Only the replay lane is paused. Live samples have their own quota.
            next_time = time.time() + min(60, 2 ** min(pending.attempts, 6))
            self._db.execute(
                "UPDATE queue SET attempts=attempts+1,retry_at=?,reason=? WHERE seq=?",
                (next_time, reason, pending.ids[0]))

    def status(self) -> dict[str, int | float]:
        with self._lock:
            # Retain a bounded sample of quarantined records for offline inspection.
            with self._db:
                removed = 0
                while self._db.execute(
                    "SELECT coalesce(sum(charged),0) FROM counters WHERE isolated=1"
                ).fetchone()[0] > self.limit // 10:
                    n = self._db.execute(
                        "DELETE FROM queue WHERE seq IN (SELECT seq FROM queue WHERE reason!='' "
                        "ORDER BY seq LIMIT 64)").rowcount
                    if not n:
                        break
                    removed += n
                self._db.execute("DELETE FROM counters WHERE records=0")
            self.evicted += removed
            counts = self._db.execute(
                "SELECT isolated, sum(records),sum(bytes) FROM counters GROUP BY isolated").fetchall()
            oldest = self._db.execute(
                "SELECT received FROM queue WHERE reason='' ORDER BY seq LIMIT 1").fetchone()
            result: dict[str, int | float] = {
                "backlog": 0, "backlog_bytes": 0, "oldest_pending": 0, "quarantined": 0,
                "quarantine_bytes": 0, "spool_limit_bytes": self.limit,
                "spool_used_bytes": self._usage(), "quarantine_evicted": self.evicted,
            }
            for isolated, count, size in counts:
                if not isolated:
                    result.update(backlog=count, backlog_bytes=size,
                                  oldest_pending=oldest[0] if oldest else 0)
                else:
                    result.update(quarantined=count, quarantine_bytes=size)
            return result

    def close(self) -> None:
        with self._lock:
            self._db.close()

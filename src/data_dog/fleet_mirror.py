"""Publish consistent queue snapshots to an explicitly configured independent volume."""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from .fleet_spool import FleetSpool, _scope

LOG = logging.getLogger(__name__)


class _Conflict(Exception):
    pass


def _existing(path: Path) -> tuple[str, str, int, float]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute(
            "SELECT scope,generation,seq,captured FROM spool_identity "
            "CROSS JOIN mirror_sequence CROSS JOIN mirror_snapshot"
        ).fetchone()
        if not row:
            raise _Conflict
        return row


class FleetMirror:
    def __init__(self, spool: FleetSpool):
        self.spool = spool
        self.root = os.getenv("DD_FLEET_MIRROR_DIR", "").strip()
        try:
            interval = int(os.getenv("DD_FLEET_MIRROR_INTERVAL_S", "60"))
        except ValueError:
            interval = 60
        self.interval = max(5, min(interval, 86400))
        self._status: dict[str, Any] = {
            "enabled": bool(self.root), "state": "waiting" if self.root else "disabled",
            "last_success": 0.0, "bytes": 0, "interval_s": self.interval, "failures": 0,
        }

    def status(self) -> dict[str, Any]:
        return self._status.copy()

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.publish()
            stop.wait(self.interval)

    def publish(self) -> None:
        if not self.root:
            return
        self._status = {**self._status, "state": "copying"}
        try:
            captured, size = self._publish()
        except Exception as exc:
            state = "conflict" if isinstance(exc, _Conflict) else "failed"
            self._status = {**self._status, "state": state,
                            "failures": self._status["failures"] + 1}
            LOG.warning("队列镜像未发布，保留上份快照 (%s)", type(exc).__name__)
        else:
            self._status = {**self._status, "state": "ready",
                            "last_success": captured, "bytes": size}

    def _publish(self) -> tuple[float, int]:
        root = Path(self.root).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("请提供已挂载的绝对目录")
        if root.samefile(self.spool.path.parent.parent):
            raise _Conflict
        scope = _scope(self.spool.tenant, self.spool.stable_id)
        directory = root / scope
        directory.mkdir(mode=0o700, exist_ok=True)
        target = directory / "queue.sqlite3"
        if directory.samefile(self.spool.path.parent) or target.is_symlink():
            raise _Conflict
        # A distinct lock file survives replacement of the snapshot inode. Refuse
        # to publish if this volume cannot provide exclusive SQLite locks.
        with closing(sqlite3.connect(directory / "publisher.sqlite3", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                raise _Conflict from exc
            with tempfile.TemporaryDirectory(dir=self.spool.path.parent) as staging:
                path = Path(staging) / "local.sqlite3"
                with closing(sqlite3.connect(path)) as local:
                    generation, sequence, captured = self.spool.snapshot(local)
                    with local:
                        local.execute("CREATE TABLE mirror_snapshot (captured REAL NOT NULL)")
                        local.execute("INSERT INTO mirror_snapshot VALUES(?)", (captured,))
                if target.exists():
                    old_scope, old_generation, old_seq, old_time = _existing(target)
                    if (old_scope != scope or old_generation != generation
                            or old_seq >= sequence or old_time > captured):
                        raise _Conflict
                size = path.stat().st_size
                pending = tempfile.NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False)
                temp = Path(pending.name)
                try:
                    with pending, path.open("rb") as src:
                        shutil.copyfileobj(src, pending, 1024 * 1024)
                        pending.flush()
                        os.fsync(pending.fileno())
                    if (temp.stat().st_size != size
                            or _existing(temp) != (scope, generation, sequence, captured)):
                        raise OSError("镜像复制不完整")
                    os.replace(temp, target)
                finally:
                    temp.unlink(missing_ok=True)
                return captured, size

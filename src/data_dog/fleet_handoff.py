"""Opt-in, read-only handoff from an accessible offline collector spool."""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from .fleet.operations import LEASE_SECONDS
from .fleet_spool import FleetSpool, _directory, _scope
from .storage.db import session_scope
from .storage.models import FleetDevice, FleetNode

LOG = logging.getLogger(__name__)


class Handoff:
    def __init__(self, target: FleetSpool, node: str):
        self.target = target
        self.node = node
        self.origin = os.getenv("DD_FLEET_HANDOFF_FROM", "").strip()
        self.root = os.getenv("DD_FLEET_HANDOFF_DIR", "").strip()
        self.state = "waiting" if self.origin else "disabled"
        self.copied = self.skipped = 0

    def status(self) -> dict[str, Any]:
        return {"from": self.origin, "state": self.state,
                "copied": self.copied, "skipped": self.skipped}

    def sync(self, owned: dict[str, dict]) -> None:
        if not self.origin:
            return
        if self.origin == self.target.stable_id:
            self.state = "same_node"
            return
        if not owned:
            self.state = "waiting"
            return
        try:
            self.state = self._receive(owned)
        except Exception as exc:
            # Optional recovery must never take live acquisition offline.
            if self.state != "unavailable":
                LOG.warning("旧队列暂不可用，采集继续 (%s)", type(exc).__name__)
            self.state = "unavailable"

    def _receive(self, owned: dict[str, dict]) -> str:
        tenant = self.target.tenant
        scope = _scope(tenant, self.origin)
        root = Path(self.root).expanduser() if self.root else _directory()
        path = (root / scope / "queue.sqlite3").absolute()
        # No immutable=1: it bypasses the active writer's exclusive lock.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as source:
            source.execute("PRAGMA trusted_schema=OFF")
            source.execute("PRAGMA query_only=ON")
            source.execute("BEGIN")
            identity = source.execute(
                "SELECT scope,generation FROM spool_identity WHERE singleton=1").fetchone()
            if not identity or identity[0] != scope or not identity[1]:
                raise ValueError("无法确认源队列归属")
            if source.execute(
                "SELECT 1 FROM sqlite_master WHERE name='mirror_snapshot'"
            ).fetchone():
                captured = source.execute("SELECT captured FROM mirror_snapshot").fetchone()[0]
                max_age = int(os.getenv("DD_FLEET_HANDOFF_MAX_AGE_S", "86400"))
                if max_age <= 0 or not -60 <= time.time() - captured <= max_age:
                    return "stale"
            with session_scope(tenant_id=tenant) as s:
                recent = s.query(FleetNode).filter(
                    FleetNode.tenant_id == tenant,
                    FleetNode.heartbeat > time.time() - LEASE_SECONDS)
                if any((n.details.get("spool_id") or n.node_id) == self.origin
                       and not n.details.get("stopped") for n in recent):
                    return "source_online"

            remaining = 48
            state = "idle"
            for key, spec in owned.items():
                revision = spec["revision"]
                with session_scope(tenant_id=tenant) as s:
                    # Re-check the lease acquired by sync under a device lock. Ingest
                    # independently fences this again at the time of remote commit.
                    query = s.query(FleetDevice).filter_by(
                        tenant_id=tenant, device_id=key, owner=self.node,
                        enabled=1, revision=revision)
                    if s.get_bind().dialect.name == "sqlite":
                        query.update({"last_seen": FleetDevice.last_seen},
                                     synchronize_session=False)
                    row = query.with_for_update().first()
                    if row is None or row.lease_until <= time.time():
                        continue
                    copied, skipped, full = self.target.receive(
                        source, identity, key, revision, row.serial, remaining,
                        row.lease_until)
                    self.copied += copied
                    self.skipped += skipped
                    remaining -= copied + skipped
                    if full:
                        return "capacity"
                    if copied or skipped:
                        state = "copying"
                    if not remaining:
                        return state
            return state

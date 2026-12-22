"""Tenant queue snapshots and operator-controlled retention of minute rollups."""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import Field
from sqlalchemy import and_, case, func

from ... import audit
from ...fleet_retention import BatchChanged, Policy, _eligible, _snapshot, delete_batch
from ...storage.db import session_scope
from ...storage.models import FleetDevice, FleetMinute, FleetNode, FleetWarning
from ..deps import require_ops_token_scope, require_tenant
from ..fleet_monitor import unread_warning

router = APIRouter(prefix="/v1/fleet/operations", tags=["fleet"])
PREVIEW_SECONDS = 300


def _queue(row: FleetNode, now: float) -> dict[str, Any]:
    data = row.details

    def number(name: str) -> int:
        value = data.get(name, 0)
        return max(0, int(value)) if isinstance(value, (int, float)) else 0

    pending = number("backlog")
    oldest = number("oldest_pending")
    age = int(max(0, now - oldest)) if pending and oldest else None
    used, limit = number("spool_used_bytes"), number("spool_limit_bytes")
    online = not data.get("stopped") and 0 <= now - row.heartbeat < 30
    alerts = []
    if not online:
        alerts.append("节点离线")
    if limit and used * 10 >= limit * 8:
        alerts.append("队列占用达到 80%")
    if age is not None and age >= 300:
        alerts.append("待发送超过 5 分钟")
    if number("quarantined"):
        alerts.append("存在隔离记录")
    if number("quarantine_evicted") or number("dropped"):
        alerts.append("本次运行发生丢弃")
    if data.get("errors"):
        alerts.append("采集异常")
    if data.get("waiting_for_lease"):
        alerts.append("等待设备租约")
    handoff = data.get("handoff")
    transfer = None
    if isinstance(handoff, dict) and handoff.get("from"):
        transfer = {"from": str(handoff["from"])[:120],
                    "state": str(handoff.get("state") or "unknown")[:40],
                    **{k: max(0, handoff[k]) if type(handoff.get(k)) is int else 0
                       for k in ("copied", "skipped")}}
        if transfer["state"] in {"capacity", "unavailable", "same_node", "stale"} or transfer["skipped"]:
            alerts.append("旧队列交接需复核")
    info = data.get("mirror")
    mirror = None
    if isinstance(info, dict) and info.get("enabled") is True:
        mirror = {"state": str(info.get("state") or "unknown")[:40],
                  **{k: max(0, int(info[k])) if type(info.get(k)) in (int, float) else 0
                     for k in ("last_success", "interval_s", "bytes", "failures")}}
        if mirror["state"] == "failed":
            alerts.append("队列备份失败")
        elif mirror["state"] == "conflict":
            alerts.append("队列备份节点冲突")
    return {
        "mirror": mirror,
        "handoff": transfer,
        "id": row.node_id, "heartbeat": row.heartbeat, "online": online,
        "collector_version": str(data.get("collector_version") or "")[:80],
        "collector_image": str(data.get("collector_image") or "")[:512],
        "backlog": pending, "backlog_bytes": number("backlog_bytes"),
        "quarantined": number("quarantined"), "oldest_age_s": age,
        "used_bytes": used, "limit_bytes": limit, "alerts": alerts,
        "active": 0, "urgent": 0, "unacknowledged": 0,
    }


@router.get("/queues")
def queues(tenant: str = Depends(require_tenant)) -> dict[str, Any]:
    now = time.time()
    nodes: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    active = urgent = unacknowledged = unassigned = 0
    with session_scope(tenant_id=tenant) as s:
        # Restarts change the node id but retain the local spool directory.
        for row in s.query(FleetNode).filter_by(tenant_id=tenant).order_by(
            FleetNode.heartbeat.desc(), FleetNode.node_id
        ):
            spool = row.details.get("spool_id") or row.node_id
            if spool not in seen:
                seen.add(spool)
                nodes[row.node_id] = _queue(row, now)

        report = s.query(
            FleetDevice.owner, func.count(),
            func.sum(case((FleetWarning.level == "urgent", 1), else_=0)),
            func.sum(case((unread_warning(), 1), else_=0)),
        ).select_from(FleetWarning).outerjoin(FleetDevice, and_(
            FleetDevice.tenant_id == FleetWarning.tenant_id,
            FleetDevice.device_id == FleetWarning.device_id,
            FleetDevice.lease_until > now,
        )).filter(
            FleetWarning.tenant_id == tenant, FleetWarning.state == "active",
        ).group_by(FleetDevice.owner)
        for owner, count, high, unseen in report:
            active += count
            urgent += high
            unacknowledged += unseen
            if owner in nodes:
                nodes[owner].update(active=count, urgent=high, unacknowledged=unseen)
            else:
                unassigned += count
    rows = sorted(nodes.values(), key=lambda r: (not r["alerts"], -r["backlog"], r["id"]))
    return {
        "tenant": tenant, "at": now, "nodes": rows, "active": active, "urgent": urgent,
        "unacknowledged": unacknowledged, "unassigned": unassigned,
        "backlog": sum(r["backlog"] for r in rows),
        "quarantined": sum(r["quarantined"] for r in rows),
    }


class Purge(Policy):
    issued: int = Field(gt=0)
    snapshot: str = Field(pattern="^[a-f0-9]{64}$")
    confirm: str = Field(max_length=80)


@router.post("/retention/preview")
def preview(policy: Policy, tenant: str = Depends(require_tenant)) -> dict[str, Any]:
    issued = int(time.time())
    with session_scope(tenant_id=tenant) as s:
        cutoff, query = _eligible(s, tenant, policy, issued)
        eligible = query.count()
        rows = query.order_by(FleetMinute.minute, FleetMinute.device_id).limit(policy.batch_size).all()
        return {
            **policy.model_dump(), "tenant": tenant, "issued": issued,
            "expires": issued + PREVIEW_SECONDS, "cutoff": cutoff,
            "snapshot": _snapshot(tenant, policy, issued, rows),
            "eligible": eligible, "count": len(rows),
            "devices": len({r.device_id for r in rows}),
            "first": rows[0].minute if rows else None, "last": rows[-1].minute if rows else None,
        }


@router.post("/retention/purge")
def purge(
    policy: Purge,
    tenant: str = Depends(require_tenant),
    scope: dict[str, str] = Depends(require_ops_token_scope),
    confirmed: str | None = Header(default=None, alias="X-Confirm-Tenant"),
) -> dict[str, Any]:
    if confirmed != tenant:
        raise HTTPException(400, "请在 X-Confirm-Tenant 中确认租户")
    if not 0 <= time.time() - policy.issued < PREVIEW_SECONDS:
        raise HTTPException(409, "预览已过期，请重新预览")
    with session_scope(tenant_id=tenant) as s:
        cutoff, query = _eligible(s, tenant, policy, policy.issued)
        rows = query.order_by(FleetMinute.minute, FleetMinute.device_id).limit(
            policy.batch_size
        ).with_for_update().all()
        if not rows or _snapshot(tenant, policy, policy.issued, rows) != policy.snapshot:
            raise HTTPException(409, "待清理批次已变化，请重新预览")
        count = len(rows)
        if policy.confirm != f"PURGE {policy.source} {count}":
            raise HTTPException(400, "清理确认内容不匹配")
        try:
            delete_batch(s, tenant, policy, rows)
        except BatchChanged as exc:
            raise HTTPException(409, str(exc)) from exc
    audit.record(action="fleet.minutes.purge", outcome="ok", tenant_id=tenant,
                 key_id=scope["key_id"], target=policy.source,
                 detail={"deleted": count, "cutoff": cutoff, "snapshot": policy.snapshot})
    return {"tenant": tenant, "source": policy.source, "cutoff": cutoff, "deleted": count}

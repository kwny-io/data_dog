"""Bounded, opt-in retention of fleet minute rollups. Never touches raw events."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_
from sqlalchemy.orm import Session

from .audit import make_audit_id
from .storage import repository
from .storage.db import session_scope
from .storage.models import FleetDevice, FleetMinute


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["live", "simulation"]
    keep_days: int = Field(ge=1, le=3650)
    batch_size: int = Field(ge=1, le=200)


def _eligible(s: Session, tenant: str, policy: Policy, issued: int):
    cutoff = issued // 60 * 60 - policy.keep_days * 86400
    query = s.query(FleetMinute).join(FleetDevice, and_(
        FleetDevice.tenant_id == FleetMinute.tenant_id,
        FleetDevice.device_id == FleetMinute.device_id,
    )).filter(
        FleetMinute.tenant_id == tenant,
        FleetDevice.source == policy.source,
        FleetMinute.minute < cutoff,
    )
    return cutoff, query


def _snapshot(tenant: str, policy: Policy, issued: int, rows: list[FleetMinute]) -> str:
    payload = [
        tenant, policy.source, policy.keep_days, policy.batch_size, issued,
        [(r.device_id, r.minute, r.samples, r.crossings, r.temperature, r.current, r.torque)
         for r in rows],
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


class BatchChanged(RuntimeError):
    pass


def delete_batch(s: Session, tenant: str, policy: Policy, rows: list[FleetMinute]) -> None:
    # SQLite ignores FOR UPDATE. Match every row to the observed values and
    # roll back the entire batch if telemetry was backfilled in the meantime.
    for row in rows:
        deleted = s.query(FleetMinute).filter_by(
            tenant_id=tenant, device_id=row.device_id, minute=row.minute,
            samples=row.samples, crossings=row.crossings, temperature=row.temperature,
            current=row.current, torque=row.torque,
        ).filter(s.query(FleetDevice).filter_by(
            tenant_id=tenant, device_id=row.device_id, source=policy.source,
        ).exists()).delete(synchronize_session=False)
        if deleted != 1:
            raise BatchChanged("汇总已变化，已撤销本批操作，请重新预览")


def run(tenant: str, policy: Policy, *, max_batches: int, apply: bool = False) -> dict[str, Any]:
    if not tenant or tenant.strip() != tenant or len(tenant) > 80 or not 1 <= max_batches <= 100:
        raise ValueError("invalid tenant or batch count")
    issued = int(time.time())
    report: dict[str, Any] = dict(tenant=tenant, **policy.model_dump(), applied=apply,
                                  max_batches=max_batches, deleted=0, batches=0)
    for batch in range(max_batches):
        with session_scope(tenant_id=tenant) as s:
            cutoff, query = _eligible(s, tenant, policy, issued)
            report["cutoff"] = cutoff
            if not apply:
                return {**report, "eligible": query.count()}
            rows = query.order_by(FleetMinute.minute, FleetMinute.device_id).limit(
                policy.batch_size).with_for_update().all()
            if not rows:
                break
            digest = _snapshot(tenant, policy, issued, rows)
            delete_batch(s, tenant, policy, rows)
            repository.save_audit(
                s, tenant_id=tenant, audit_id=make_audit_id(), ts=time.time(),
                actor="fleet_retention", action="fleet.minutes.scheduled", outcome="ok",
                target=policy.source, detail={"snapshot": digest, "cutoff": cutoff,
                                              "batch": batch + 1, "deleted": len(rows)})
        report["deleted"] += len(rows)
        report["batches"] += 1
        if len(rows) < policy.batch_size:
            break
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--source", required=True, choices=["simulation", "live"])
    parser.add_argument("--keep-days", type=int, required=True)
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--max-batches", type=int, default=5)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    args = parser.parse_args(argv)
    if not os.getenv("DD_DATABASE_URL", "").strip():
        parser.error("请显式设置 DD_DATABASE_URL")
    try:
        policy = Policy(source=args.source, keep_days=args.keep_days, batch_size=args.batch_size)
    except ValidationError as exc:
        parser.error(str(exc))
    if not 1 <= args.max_batches <= 100 or ":" in args.tenant or not args.tenant.strip():
        parser.error("请检查租户和批次数量")
    confirmation = (f"{args.tenant}:{args.source}:{args.keep_days}:"
                    f"{args.batch_size}:{args.max_batches}")
    if args.apply and args.confirm != confirmation:
        parser.error("请预览后通过 --confirm 确认本次清理范围")
    result = run(args.tenant, policy, max_batches=args.max_batches, apply=args.apply)
    if not args.apply:
        result["confirmation"] = confirmation
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

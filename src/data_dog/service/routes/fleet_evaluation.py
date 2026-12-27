"""Independent operator labels and paired, event-time rule/AI evaluation."""
from __future__ import annotations

import math
import time
import uuid
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median, quantiles
from typing import Any, Literal, TypeGuard

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, literal, select, union_all
from sqlalchemy.orm import Session

from ...data_plane.candidate import _parse_time
from ...storage.db import session_scope
from ...storage.models import (
    CandidateRow,
    FleetDevice,
    FleetLabel,
    InvestigationRunLogRow,
    ReportRow,
    TelemetryEventRow,
)
from ..deps import require_tenant
from ..fleet import get_device

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])


class LabelEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False, extra="forbid")
    label_id: str = Field(default="", max_length=40)
    revision: int = Field(default=0, ge=0)
    component: str = Field(pattern=r"^joint_motor\.[a-zA-Z0-9_.-]+$", max_length=120)
    started: float = Field(ge=0, le=253402300799)
    ended: float = Field(ge=0, le=253402300799)
    kind: Literal["fault", "normal", "withdrawn"]
    fault_at: float | None = None
    note: str = Field(min_length=1, max_length=1000)


def _public(row: FleetLabel) -> dict[str, Any]:
    return {"label_id": row.label_id, "revision": row.revision, "component": row.component,
            "started": row.started, "ended": row.ended, "kind": row.kind,
            "updated": row.updated, "fault_at": row.details.get("fault_at"),
            "note": row.details.get("note", "")}


@router.post("/devices/{key}/labels")
def save_label(key: str, edit: LabelEdit, tenant: str = Depends(require_tenant)):
    if edit.started >= edit.ended:
        raise HTTPException(422, "起始时间需早于结束时间")
    if edit.fault_at is not None and (edit.kind != "fault"
                                      or not edit.started <= edit.fault_at < edit.ended):
        raise HTTPException(422, "故障时刻需位于故障标注区间内，不含结束时刻")
    with session_scope(tenant_id=tenant) as s:
        # Lock the common device before checking intersection, including on first insert.
        if s.get_bind().dialect.name == "sqlite":
            s.query(FleetDevice).filter_by(tenant_id=tenant, device_id=key).update(
                {"last_seen": FleetDevice.last_seen}, synchronize_session=False)
        device = s.get(FleetDevice, (tenant, key), with_for_update=True)
        if not device:
            raise HTTPException(404, "设备未登记")
        labels = s.query(FleetLabel).filter_by(tenant_id=tenant, device_id=key)
        previous = []
        if edit.label_id:
            row = labels.filter_by(label_id=edit.label_id).first()
            if not row:
                raise HTTPException(404, "未找到该设备的标注")
            if edit.revision != row.revision or row.kind == "withdrawn":
                raise HTTPException(409, "标注已变化，请刷新列表")
            previous = [*row.details.get("history", []), _public(row)]
        else:
            if edit.revision or edit.kind == "withdrawn":
                raise HTTPException(422, "新增标注不能携带旧版本或撤回状态")
            row = FleetLabel(tenant_id=tenant, device_id=key, label_id=uuid.uuid4().hex)
        if edit.kind != "withdrawn" and labels.filter(
            FleetLabel.component == edit.component, FleetLabel.kind != "withdrawn",
            FleetLabel.label_id != row.label_id, FleetLabel.started < edit.ended,
            FleetLabel.ended > edit.started,
        ).first():
            raise HTTPException(409, "同一部件的有效标注时间重叠，请编辑原标注或缩短区间")
        if edit.kind != "withdrawn":
            row.component, row.started, row.ended = edit.component, edit.started, edit.ended
        row.revision = edit.revision + 1
        row.updated = time.time()
        row.kind = edit.kind
        row.details = {"fault_at": edit.fault_at, "note": edit.note, "history": previous,
                       "source": device.source}
        s.add(row)
        s.flush()
        return {"ok": True, "item": _public(row)}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="microseconds")


def _coverage(s: Session, tenant: str, key: str, labels: list[FleetLabel]) -> set[str]:
    """Bound bind counts and avoid scanning or counting every high-rate frame."""
    covered: set[str] = set()
    t = TelemetryEventRow
    for i in range(0, len(labels), 100):
        probes = [
            select(literal(label.label_id)).where(exists().where(
                t.tenant_id == tenant, t.device_sn == key, t.component_ref == label.component,
                t.occurred_at >= _iso(label.started), t.occurred_at < _iso(label.ended),
            ))
            for label in labels[i:i + 100]
        ]
        covered.update(s.execute(union_all(*probes)).scalars())
    return covered


def _sample_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Count intervals before paging. Missing telemetry is separate from abstentions."""
    statuses = Counter(r["status"] for r in rows)
    with_samples = len(rows) - statuses["no_samples"]
    faults = [r for r in rows if r["kind"] == "fault"]
    sampled_faults = sum(r["status"] != "no_samples" for r in faults)

    def counts(mode: str) -> dict[str, Any]:
        decided = sum(r[mode] is not None for r in rows)
        return {
            "with_samples": with_samples,
            "no_samples": statuses["no_samples"],
            "decided": decided,
            "undecided": with_samples - decided,
            "sampled_faults": sampled_faults,
            "decided_faults": sum(r[mode] is not None for r in faults),
            "decision_coverage": decided / with_samples if with_samples else None,
        }

    return {
        "fault_labels": len(faults),
        "rule": counts("rule"),
        "ai": counts("ai"),
        "ai_undecided": {key: statuses[key] for key in ("no_candidate", "no_report", "unresolved")},
    }


def _outcome(kind: str, prediction: bool | None) -> str | None:
    if prediction is None:
        return None
    if kind == "fault":
        return "tp" if prediction else "fn"
    return "fp" if prediction else "tn"


def _metrics(rows: list[dict[str, Any]], mode: str) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    leads = []
    normal_seconds = 0.0
    normal_end = -math.inf
    # Both the full and paired rows are ordered by label start for a single device.
    # Count each component label, but add overlapping normal time only once.
    for r in rows:
        outcome = r[mode + "_outcome"]
        if outcome is None:
            continue
        counts[outcome] += 1
        if r["kind"] == "normal":
            if r["ended"] > normal_end:
                normal_seconds += r["ended"] - max(normal_end, r["started"])
                normal_end = r["ended"]
        elif outcome == "tp" and r["fault_at"] is not None:
            leads.append(r["fault_at"] - r[mode + "_at"])
    tp, fp, tn, fn = counts["tp"], counts["fp"], counts["tn"], counts["fn"]
    normals, faults = tn + fp, tp + fn
    quartiles = quantiles(leads, n=4, method="inclusive") if len(leads) >= 4 else None
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "decided": tp + fp + tn + fn,
            "decided_normals": normals, "decided_faults": faults,
            "false_positive_rate": fp / normals if normals else None,
            "false_negative_rate": fn / faults if faults else None,
            "normal_label_union_s": normal_seconds,
            "fp_per_24h_normal_label": fp * 86400 / normal_seconds if normal_seconds else None,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
            "lead_p25_s": quartiles[0] if quartiles else None,
            "lead_p75_s": quartiles[2] if quartiles else None,
            "lead_s": median(leads) if leads else None, "timed_hits": len(leads)}


def _cost(usage: dict[str, Any], prices: tuple[float, float] | None) -> float | None:
    def valid(value: Any) -> TypeGuard[int | float]:
        return type(value) in (int, float) and 0 <= value <= 1e18 and math.isfinite(value)

    if prices is not None:
        a, b = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if valid(a) and valid(b) and a + b > 0:
            return (a * prices[0] + b * prices[1]) / 1_000_000
        return None
    cost, tokens = usage.get("cost_usd"), usage.get("total_tokens")
    if usage.get("cost_estimated") is False and valid(cost) and valid(tokens) and tokens > 0:
        return float(cost)
    return None


def _evaluate(s: Session, tenant: str, key: str, labels: list[FleetLabel],
              prices: tuple[float, float] | None) -> dict[str, Any]:
    # Half-open, disjoint intervals assign a trigger to at most one label.
    covered = _coverage(s, tenant, key, labels)
    grouped: dict[str, list[FleetLabel]] = defaultdict(list)
    for label in labels:
        if label.label_id in covered:
            grouped[label.component].append(label)
    starts = {part: [r.started for r in batch] for part, batch in grouped.items()}
    hits: dict[str, dict[str, float]] = defaultdict(dict)
    triggered: set[str] = set()
    c = CandidateRow
    if grouped:
        query = s.query(c.candidate_id, c.component_ref, c.window_start, c.rule_matches).filter(
            c.tenant_id == tenant, c.device_sn == key)
        for cid, part, stamp, matches in query.yield_per(500):
            if part not in grouped:
                continue
            moment = _parse_time(stamp)
            if not moment:
                continue
            at = moment.timestamp()
            i = bisect_right(starts[part], at) - 1
            if i >= 0 and at < grouped[part][i].ended:
                hits[grouped[part][i].label_id][cid] = at
                if matches:
                    triggered.add(cid)

    candidates = sorted(cid for batch in hits.values() for cid in batch)
    verdicts: dict[str, str] = {}
    latest: dict[str, tuple[float, str]] = {}
    durations: list[float] = []
    costs: list[float] = []
    successes = 0
    run, report = InvestigationRunLogRow, ReportRow
    for start in range(0, len(candidates), 300):
        ids = candidates[start:start + 300]
        # The agent's canonical report key survives retention of shorter-lived run logs.
        by_report: dict[str, str] = {"inv_" + cid: cid for cid in ids}
        runs = s.query(run.candidate_id, run.report_id, run.duration_ms, run.usage).filter(
            run.tenant_id == tenant, run.candidate_id.in_(ids), run.status == "succeeded")
        for cid, rid, duration, usage in runs:
            successes += 1
            if rid:
                by_report[rid] = cid
            if duration and math.isfinite(duration) and duration > 0:
                durations.append(duration)
            cost = _cost(usage or {}, prices)
            if cost is not None:
                costs.append(cost)
        keys = list(by_report)
        for j in range(0, len(keys), 400):
            reports = s.query(report.investigation_id, report.candidate_refs,
                              report.disposition, report.created_at).filter(
                report.tenant_id == tenant, report.investigation_id.in_(keys[j:j + 400])
            )
            for rid, refs, decision, created in reports:
                cid = by_report[rid]
                if refs == [cid] and (cid not in latest or latest[cid] < (created, rid)):
                    latest[cid] = (created, rid)
                    verdicts[cid] = decision

    rows = []
    for label in labels:
        samples = label.label_id in covered
        events = hits.get(label.label_id, {})
        rule_at = min((ts for cid, ts in events.items() if cid in triggered), default=None)
        ai_at = min((ts for cid, ts in events.items() if verdicts.get(cid) == "confirmed"),
                    default=None)
        rejected = bool(events) and all(verdicts.get(cid) == "rejected" for cid in events)
        if not samples:
            status = "no_samples"
        elif ai_at is not None or rejected:
            status = "decided"
        elif not events:
            status = "no_candidate"
        elif not any(cid in verdicts for cid in events):
            status = "no_report"
        else:
            status = "unresolved"
        rule = rule_at is not None if samples else None
        ai = ai_at is not None if status == "decided" else None
        rows.append({**_public(label), "status": status, "candidates": len(events),
                     "rule": rule, "rule_at": rule_at, "rule_outcome": _outcome(label.kind, rule),
                     "ai": ai, "ai_at": ai_at, "ai_outcome": _outcome(label.kind, ai)})
    paired = [r for r in rows if r["ai"] is not None and r["rule"] is not None]
    return {"items": rows, "total": len(rows), "paired": len(paired),
            "sample_summary": _sample_summary(rows),
            "rule": _metrics(rows, "rule"), "paired_rule": _metrics(paired, "rule"),
            "paired_ai": _metrics(paired, "ai"),
            "runs": {"successes": successes, "timed": len(durations), "priced": len(costs),
                     "median_ms": median(durations) if durations else None,
                     "mean_usd": sum(costs) / len(costs) if costs else None}}


@router.get("/devices/{key}/evaluation")
def evaluation(key: str, tenant: str = Depends(require_tenant), component: str = "",
               export: bool = False,
               input_usd: float | None = Query(None, ge=0, le=1e9),
               output_usd: float | None = Query(None, ge=0, le=1e9),
               offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    prices = None
    if input_usd is not None or output_usd is not None:
        if input_usd is None or output_usd is None:
            raise HTTPException(422, "估算费用需同时提供输入和输出单价")
        prices = (input_usd, output_usd)
    with session_scope(tenant_id=tenant) as s:
        device = get_device(s, tenant, key)
        query = s.query(FleetLabel).filter_by(tenant_id=tenant, device_id=device.device_id)
        if component:
            query = query.filter_by(component=component)
        labels = query.filter(FleetLabel.kind.in_(("normal", "fault"))).order_by(
            FleetLabel.started, FleetLabel.label_id).all()
        result = _evaluate(s, tenant, key, labels, prices)
        result["items"].reverse()
        if export:
            return {"ok": True, "schema": "fleet-evaluation-v1", "device_id": device.device_id,
                    "source": device.source, "component": component, "generated_at": time.time(),
                    "input_usd_per_million": input_usd, "output_usd_per_million": output_usd,
                    "fp_frequency_basis": "one fp per component label / union of decided normal "
                                          "labels on this device, scaled to 24h (not uptime)",
                    "lead_basis": "fault_at - candidate.window_start", **result}
        result["items"] = result["items"][offset:offset + limit]
        return {"ok": True, "source": device.source, **result}

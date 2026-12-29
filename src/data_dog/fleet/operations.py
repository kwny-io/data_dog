"""Tenant-scoped fleet registration, data-plane ingestion and collector fencing."""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import timezone
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, tuple_
from sqlalchemy.orm import Session

from ..data_plane.candidate import _parse_time
from ..storage import repository as repo
from ..storage.models import FleetDevice, FleetNode, TelemetryEventRow
from .axes import tag_axes
from .monitor import archive_revision, record

LEASE_SECONDS = 30


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    serial: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,60}$")
    source: Literal["live", "simulation"]
    channel: Literal["http", "file", "mqtt", "dds"]
    name: str = Field(default="", max_length=80)
    enabled: bool = False
    firmware: str = Field(default="3.2.1", pattern=r"^3\.[1-9][0-9]*(\.\d+)?$")
    topic: str = Field(default="", max_length=140, pattern=r"^[a-zA-Z0-9_./-]*$")
    dds_condition: str = Field(default="", max_length=40, pattern=r"^[^\x00-\x1f]*$")
    temperature: float = Field(default=95, gt=0, le=250)
    current: float | None = Field(default=None, gt=0, le=10000)
    torque: float | None = Field(default=None, gt=0, le=10000)
    revision: int = Field(default=0, ge=0)


def device_key(source: str, serial: str) -> str:
    return f"fleet.{source}.{serial}"


def get_device(s: Session, tenant: str, key: str) -> FleetDevice:
    row = s.get(FleetDevice, (tenant, key))
    if row is None:
        raise HTTPException(404, "设备未登记")
    return row


def describe(d: FleetDevice) -> dict[str, Any]:
    return {**d.config, "id": d.device_id, "serial": d.serial, "source": d.source,
            "channel": d.channel, "enabled": bool(d.enabled), "revision": d.revision,
            "last_seen": d.last_seen, "owner": d.owner if d.lease_until > time.time() else ""}


def register(s: Session, tenant: str, spec: Profile) -> FleetDevice:
    key = device_key(spec.source, spec.serial)
    if spec.channel == "mqtt":
        if not spec.topic:
            raise HTTPException(422, "需要 MQTT 主题")
        others = s.query(FleetDevice).filter_by(tenant_id=tenant, channel="mqtt").filter(
            FleetDevice.device_id != key)
        if any(other.config.get("topic") == spec.topic for other in others):
            raise HTTPException(409, "每个设备必须使用独立 MQTT 主题")
    cfg = spec.model_dump(exclude={"source", "serial", "enabled", "channel", "revision"})
    row = s.get(FleetDevice, (tenant, key))
    if row is None:
        if spec.revision:
            raise HTTPException(409, "设备已变更")
        row = FleetDevice(tenant_id=tenant, device_id=key, source=spec.source, serial=spec.serial,
                          channel=spec.channel, config=cfg, enabled=int(spec.enabled))
        s.add(row)
    else:
        count = s.query(FleetDevice).filter_by(tenant_id=tenant, device_id=key,
                                                revision=spec.revision).update({
            "channel": spec.channel, "config": cfg, "revision": spec.revision + 1,
            "enabled": int(spec.enabled), "owner": "", "lease_until": 0})
        if not count:
            raise HTTPException(409, "设备已存在或配置已更新，请刷新后编辑")
        archive_revision(s, row)
    s.flush()
    return row


def claim(s: Session, tenant: str, key: str, node: str, revision: int, now: float) -> bool:
    d = FleetDevice
    return bool(s.query(d).filter_by(tenant_id=tenant, device_id=key, revision=revision,
                                     enabled=1).filter(or_(d.owner == node, d.lease_until <= now))
                .update({"owner": node, "lease_until": now + LEASE_SECONDS},
                        synchronize_session=False))


def heartbeat(s: Session, tenant: str, node: str, details: dict[str, Any]) -> None:
    s.merge(FleetNode(tenant_id=tenant, node_id=node, heartbeat=time.time(), details=details))


def _utc(value: Any, stamps: dict[str, str] | None = None) -> str:
    if not isinstance(value, str) or len(value) > 40:
        raise HTTPException(422, "请填写有效的 ISO 采样时间")
    if stamps is not None and value in stamps:
        return stamps[value]
    dt = _parse_time(value)
    if not dt:
        raise HTTPException(422, "请填写有效的 ISO 采样时间")
    stamp = dt.astimezone(timezone.utc).isoformat(timespec="microseconds")
    if stamps is not None:
        stamps[value] = stamp
    return stamp


def _validate(row: FleetDevice, raw: dict[str, Any], stamps: dict[str, str]) -> dict[str, float]:
    if (raw.get("device_sn") not in (None, "", row.serial, row.device_id)
            or raw.get("firmware") != row.config["firmware"]
            or raw.get("vendor") != "unitree" or raw.get("model") != "go2"
            or raw.get("protocol_version") != "motor-log-v2"):
        raise HTTPException(422, "核对设备编号、固件及 motor-log-v2 协议")
    if (not isinstance(raw.get("event_id"), str) or not 0 < len(raw["event_id"]) <= 80
            or not isinstance(raw.get("sequence"), int)
            or not isinstance(raw.get("component_hint"), str)
            or not raw["component_hint"].startswith("joint_motor.")
            or not 12 < len(raw["component_hint"]) <= 120
            or not isinstance(raw.get("payload_inline"), str) or raw.get("payload_ref")
            or len(raw["payload_inline"].encode()) > 65536):
        raise HTTPException(422, "事件字段缺失或时间无效，只接受内联 JSON")
    _utc(raw.get("occurred_at"), stamps)
    _utc(raw.get("received_at"), stamps)
    try:
        payload = json.loads(raw["payload_inline"])
    except ValueError as exc:
        raise HTTPException(422, "载荷不是 JSON") from exc
    if not isinstance(payload, dict) or "temperature" not in payload:
        raise HTTPException(422, "缺少温度观测")
    condition = payload.get("operating_condition", "")
    if not isinstance(condition, str) or len(condition) > 40 or "\x00" in condition:
        raise HTTPException(422, "工况须为最多 40 个字符的文本")
    # Old browser exports used only the serial number, which can also be live.
    legacy_sample = (
        condition in {"sim_stand", "sim_walk", "sim_load"}
        and (raw["event_id"].startswith(("sim1-", "sim12v1-"))
             or (condition == "sim_walk" and raw["event_id"].startswith(raw["component_hint"] + "-")
                 and raw["event_id"].rsplit("-", 1)[-1].isdigit()))
    )
    if row.source == "live" and (payload.get("simulation") is True or legacy_sample):
        raise HTTPException(422, "检测到仿真日志，整批未写入。请改用仿真设备。")
    out: dict[str, float] = {}
    if "axis_convention" in payload:
        convention = payload["axis_convention"]
        if convention not in ("legacy", "standard"):
            raise HTTPException(422, "关节命名须为 legacy 或 standard")
        out["_fleet_axes"] = 1 if convention == "legacy" else 2
    for name in ("temperature", "current", "torque", "q", "roll", "pitch", "yaw"):
        if name not in payload:
            continue
        v = payload[name]
        if type(v) not in (int, float) or abs(v) > 1e7 or not math.isfinite(v):
            raise HTTPException(422, f"{name} 必须为有限数值")
        out[name] = float(v)
    return out


def ingest(s: Session, tenant: str, key: str, events: list[dict[str, Any]], *,
           auth: dict[str, Any], node: str = "", revision: int = 0,
           replayed: bool = False) -> dict[str, Any]:
    """Both HTTP and leader-owned streams pass through the existing gateway and resolver."""
    from ..plane_runtime import _state
    # Serialize deduplication, detector state and peak rollups on each device.
    if s.get_bind().dialect.name == "sqlite":
        s.query(FleetDevice).filter_by(tenant_id=tenant, device_id=key).update(
            {"last_seen": FleetDevice.last_seen}, synchronize_session=False)
    row = s.get(FleetDevice, (tenant, key), with_for_update=True, populate_existing=True)
    if row is None:
        raise HTTPException(404, "设备未登记")
    replayed = replayed or row.channel == "file"
    if not row.enabled:
        raise HTTPException(409, "设备已暂停")
    if row.channel in ("mqtt", "dds") and not node:
        raise HTTPException(409, "此设备由采集节点接入")
    if node and (row.owner != node or row.revision != revision or row.lease_until <= time.time()):
        raise HTTPException(409, "采集租约已失效")
    if not 1 <= len(events) <= 400:
        raise HTTPException(422, "单批允许 1 至 400 条记录")
    # A single frame shares its timestamps across joints. Keep conversions local
    # to this bounded batch; the device and detector state still come from SQL.
    stamps: dict[str, str] = {}
    values = {e.get("event_id"): _validate(row, e, stamps) for e in events}
    if len(values) != len(events):
        raise HTTPException(422, "同批事件编号不能重复")
    # Duplicate frame retries must not increase the detector's sample_count.
    ids = {eid: "fm_" + hashlib.sha256(f"{key}\0{eid}".encode()).hexdigest() for eid in values}
    t = TelemetryEventRow
    existing = {r[0] for r in s.query(t.event_id).filter(t.tenant_id == tenant,
                                                        t.event_id.in_(list(ids.values())))}
    fresh = [e for e in events if ids[e["event_id"]] not in existing]
    if not fresh:
        return {"ok": True, "accepted": 0, "duplicates": len(events), "candidates": 0}
    plane = _state.new_plane()
    if plane is None:
        raise HTTPException(503, "算子绑定不可用")
    fresh.sort(key=lambda e: stamps[e["occurred_at"]])
    # Restore the preceding event-time window when crossing HTTP batches or moving nodes.
    first = stamps[fresh[0]["occurred_at"]]
    previous = (s.query(t.component_ref, t.occurred_at, t.metrics)
                .filter(t.tenant_id == tenant, t.device_sn == key, t.occurred_at < first)
                .order_by(t.occurred_at.desc(), t.event_id.desc()).limit(360).all())
    last_stamp: str | None = None
    epoch: float | None = None
    for component, stamp, metrics in reversed(previous):
        if metrics.get("_fleet_revision", row.revision) != row.revision or (
            not replayed and metrics.get("_fleet_replayed")
        ):
            continue
        if stamp != last_stamp:
            last_stamp = stamp
            dt = _parse_time(stamp)
            epoch = dt.timestamp() if dt else None
        if epoch is not None:
            plane.window.push(f"{key}|{component}", metrics, occurred_at_s=epoch,
                              sequence=metrics.get("_fleet_sequence"))
    result = plane.process_batch(fresh, auth)
    if len(result.normalized) != len(fresh):
        if result.stats.rejected_by_reason.get("rate_limited"):
            raise HTTPException(429, "采样过快，请降低发送频率并稍后重传")
        raise HTTPException(422, "网关、速率限制或协议绑定拒绝了采样，请核对配置后重试")
    for event, raw in zip(result.normalized, fresh, strict=True):
        event.metrics.update(values[event.event_id])
        event.metrics["_fleet_sequence"] = raw["sequence"]
        event.metrics["_fleet_revision"] = row.revision
        event.metrics["_fleet_replayed"] = int(replayed)
        event.occurred_at = _utc(event.occurred_at, stamps)
        event.event_id = ids[event.event_id]
    # Compare-and-swap at write time: an expired or reconfigured worker cannot commit.
    fence = s.query(FleetDevice).filter_by(tenant_id=tenant, device_id=key,
                                           enabled=1, revision=row.revision)
    now = time.time()
    if node:
        fence = fence.filter(FleetDevice.owner == node, FleetDevice.lease_until > now)
    if not fence.update({"last_seen": now}, synchronize_session=False):
        raise HTTPException(409, "设备配置或采集租约已变更")
    try:
        tag_axes(result.normalized)
    except ValueError as exc:
        raise HTTPException(422, "同一采样帧中的关节命名冲突，请核对设备协议") from exc
    repo.save_fleet_telemetry(s, result.normalized, tenant_id=tenant)
    repo.save_candidates(s, result.candidates, tenant_id=tenant)
    counters = record(s, row, result.normalized, now, replayed)
    return {"ok": True, "accepted": len(fresh), "duplicates": len(existing),
            "candidates": len(result.candidates), **counters}


def history(s: Session, tenant: str, key: str, limit: int, before: str = "",
            start: str = "", end: str = "", component: str = "") -> list[dict[str, Any]]:
    t = TelemetryEventRow
    q = s.query(t.event_id, t.occurred_at, t.component_ref, t.metrics).filter(
        t.tenant_id == tenant, t.device_sn == key)
    if component:
        q = q.filter(t.component_ref == component)
    if start:
        q = q.filter(t.occurred_at >= (_utc(start) if key.startswith("fleet.") else start))
    if end:
        q = q.filter(t.occurred_at <= (_utc(end) if key.startswith("fleet.") else end))
    if before:
        try:
            stamp, eid, day = json.loads(before)
            if not isinstance(stamp, str) or not isinstance(eid, str) or not isinstance(day, int):
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "翻页标识无效") from exc
        # A row comparison exposes the seek boundary to the composite indexes.
        q = q.filter(tuple_(t.occurred_at, t.event_id, t.created_day) < (stamp, eid, day))
    rows = q.add_columns(t.created_day).order_by(t.occurred_at.desc(), t.event_id.desc(),
                                                t.created_day.desc()).limit(limit)
    return [dict(event_id=eid, occurred_at=stamp, component_ref=part, metrics=metrics,
                 created_day=day) for eid, stamp, part, metrics, day in reversed(rows.all())]

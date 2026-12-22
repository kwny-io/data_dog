"""Device assignments and manually observed service lives of replaceable parts."""
from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...prognostics import AxisConvention, LoadClass, part_profile
from ...storage.db import session_scope
from ...storage.models import FleetAsset, FleetDevice, PartCycle, WorkOrderRow
from ..deps import require_tenant
from ..fleet import describe, get_device

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Assignment(Input):
    revision: int = Field(ge=0)
    group_name: str = Field(max_length=100)
    owner: str = Field(max_length=80)
    hours: float | None = Field(default=None, ge=0, le=1e7)


class Reading(Input):
    hours: float = Field(ge=0, le=1e7)
    at: float | None = Field(default=None, gt=0)
    note: str = Field(default="", max_length=1000)
    part_model: str = Field(default="", max_length=100, pattern=r"^[^\x00-\x1f]*$")
    load_class: LoadClass = "unknown"
    axis_convention: AxisConvention = "unknown"


class Install(Reading):
    component: str = Field(max_length=120, pattern=r"^[a-zA-Z0-9_-]+(\.[a-zA-Z0-9_-]+)+$")
    serial: str = Field(default="", max_length=100)


class Change(Reading):
    revision: int = Field(ge=1)
    action: Literal["reading", "failure", "preventive", "retired"]
    order_id: str = Field(default="", max_length=64)
    replacement: str = Field(default="", max_length=100)
    replacement_part_model: str = Field(default="", max_length=100, pattern=r"^[^\x00-\x1f]*$")
    replacement_load_class: LoadClass = "unknown"


def _lock_device(s: Session, tenant: str, key: str) -> None:
    # Serialize installation and replacement even when no cycle exists to lock.
    if s.get_bind().dialect.name == "sqlite":
        s.query(FleetDevice).filter_by(tenant_id=tenant, device_id=key).update(
            {"last_seen": FleetDevice.last_seen}, synchronize_session=False)
    if s.get(FleetDevice, (tenant, key), with_for_update=True) is None:
        raise HTTPException(404, "设备未登记")


def _asset(row: FleetAsset | None) -> dict[str, Any]:
    if row is None:
        return {"revision": 0, "group_name": "", "owner": "", "hours": None, "updated": None}
    return {"revision": row.revision, "group_name": row.group_name,
            "owner": row.details.get("owner", ""), "hours": row.details.get("hours"),
            "updated": row.updated}


@router.get("/assets")
def inventory(tenant: str = Depends(require_tenant), source: Literal["", "live", "simulation"] = "",
              group: str = "", ungrouped: bool = False, search: str = "",
              offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)):
    with session_scope(tenant_id=tenant) as s:
        d, a, c = FleetDevice, FleetAsset, PartCycle
        q = (s.query(d, a).outerjoin(a, and_(a.tenant_id == d.tenant_id, a.device_id == d.device_id))
             .filter(d.tenant_id == tenant))
        if source:
            q = q.filter(d.source == source)
        group_key = func.coalesce(a.group_name, "")
        groups = [{"name": name, "count": count} for name, count in
                  q.with_entities(group_key, func.count(d.device_id)).group_by(group_key)
                  .order_by(group_key)]
        if ungrouped or group:
            q = q.filter(group_key == ("" if ungrouped else group))
        if search.strip():
            word = search.strip()
            q = q.filter(or_(d.serial.contains(word, autoescape=True),
                             a.group_name.contains(word, autoescape=True)))
        records = q.order_by(d.device_id).offset(offset).limit(limit).all()
        ids = [device.device_id for device, _ in records]
        active = {k: n for k, n in s.query(c.device_id, func.count(c.cycle_id)).filter(
            c.tenant_id == tenant, c.device_id.in_(ids), c.outcome == "active").group_by(c.device_id)}
        return {"ok": True, "total": q.count(), "groups": groups,
                "items": [{"device": describe(device), "asset": _asset(asset),
                           "active": active.get(device.device_id, 0)} for device, asset in records]}


@router.post("/devices/{key}/asset")
def assign(key: str, data: Assignment, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        _lock_device(s, tenant, key)
        asset = s.get(FleetAsset, (tenant, key))
        if data.revision != (asset.revision if asset else 0):
            raise HTTPException(409, "设备档案已变更，请刷新后再试")
        if asset is None:
            asset = FleetAsset(tenant_id=tenant, device_id=key, details={})
            s.add(asset)
        old = asset.details.get("hours")
        if old is not None and data.hours is not None and data.hours < old:
            raise HTTPException(422, "整机累计工时不能小于上次读数")
        asset.group_name = data.group_name
        asset.revision = data.revision + 1
        asset.updated = time.time()
        asset.details = {**asset.details, "owner": data.owner,
                         "hours": data.hours if data.hours is not None else old}
        s.flush()
        return {"ok": True, "asset": _asset(asset)}


def _public(c: PartCycle) -> dict[str, Any]:
    return {"id": c.cycle_id, "component": c.component, "serial": c.serial,
            **part_profile(c.details),
            "installed": c.installed, "ended": c.ended, "hours": c.hours, "outcome": c.outcome,
            "revision": c.revision, "updated": c.updated, "history": c.details.get("history", []),
            "order_id": c.details.get("order_id", ""), "next_cycle_id": c.details.get("next_cycle_id")}


@router.get("/devices/{key}/cycles")
def cycles(key: str, tenant: str = Depends(require_tenant), offset: int = Query(0, ge=0),
           limit: int = Query(20, ge=1, le=100), part_model: str = Query("", max_length=100),
           load_class: LoadClass | None = None):
    with session_scope(tenant_id=tenant) as s:
        get_device(s, tenant, key)
        q = s.query(PartCycle).filter_by(tenant_id=tenant, device_id=key)
        if part_model.strip():
            model = part_profile({"part_model": part_model})["part_model"]
            q = q.filter(func.coalesce(PartCycle.details["part_model"].as_string(), "") == model)
        if load_class is not None:
            q = q.filter(func.coalesce(PartCycle.details["load_class"].as_string(),
                                       "unknown") == load_class)
        past = q.filter(PartCycle.outcome != "active")
        orders = (s.query(WorkOrderRow).filter_by(tenant_id=tenant, device_id=key, state="closed")
                  .order_by(WorkOrderRow.updated.desc()).limit(100))
        return {"ok": True, "asset": _asset(s.get(FleetAsset, (tenant, key))),
                "active": [_public(c) for c in q.filter_by(outcome="active").order_by(PartCycle.component)],
                "total": past.count(),
                "items": [_public(c) for c in past.order_by(PartCycle.ended.desc(), PartCycle.cycle_id)
                          .offset(offset).limit(limit)],
                "orders": [{"id": o.order_id, "component": o.component, "title": o.details["title"],
                            "failure_hours": o.details.get("failure_hours")} for o in orders]}


def _entry(data: Reading, action: str) -> dict[str, Any]:
    now = time.time()
    at = data.at if data.at is not None else now
    if at > now:
        raise HTTPException(422, "发生时间不能晚于当前时间")
    return {"action": action, "hours": data.hours, "note": data.note, "at": at, "recorded": now}


def _install(s: Session, tenant: str, key: str, data: Install) -> PartCycle:
    entry = _entry(data, "install")
    profile = part_profile(data.model_dump())
    entry.update(profile)
    q = s.query(PartCycle).filter_by(tenant_id=tenant, device_id=key)
    same = q.filter_by(component=data.component)
    if same.filter_by(outcome="active").first():
        raise HTTPException(409, "此部位已有在用部件，请先结束该周期或直接更换")
    if same.filter(PartCycle.ended > entry["at"]).first():
        raise HTTPException(422, "安装时间早于上一周期的结束时间")
    if data.serial and q.filter_by(serial=data.serial, outcome="active").first():
        raise HTTPException(409, "该部件编号在本机已登记为在用")
    row = PartCycle(tenant_id=tenant, cycle_id=uuid.uuid4().hex, device_id=key,
                    component=data.component, serial=data.serial, installed=entry["at"], ended=None,
                    hours=data.hours, outcome="active", revision=1, updated=entry["recorded"],
                    details={**profile, "history": [entry], "last_at": entry["at"]})
    s.add(row)
    try:
        s.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "部件已被其他人登记，请刷新档案") from exc
    return row


@router.post("/devices/{key}/cycles")
def install(key: str, data: Install, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        _lock_device(s, tenant, key)
        return {"ok": True, "cycle": _public(_install(s, tenant, key, data))}


def _check_order(s: Session, row: PartCycle, data: Change) -> None:
    order = s.get(WorkOrderRow, (row.tenant_id, data.order_id))
    if not order or order.device_id != row.device_id or order.component != row.component:
        raise HTTPException(422, "工单必须属于当前设备和部位")
    if order.state != "closed":
        raise HTTPException(409, "请先完成工单复检")
    measured = order.details.get("failure_hours")
    if measured is not None and (data.action != "failure" or measured != data.hours):
        raise HTTPException(422, "工单已有失效读数，请核对结束类型与运行工时")
    bound = s.query(PartCycle.details).filter_by(tenant_id=row.tenant_id, device_id=row.device_id,
                                                 component=row.component)
    if any(details.get("order_id") == data.order_id for details, in bound):
        raise HTTPException(409, "该工单已关联其他使用周期")


@router.post("/devices/{key}/cycles/{cycle_id}")
def update_cycle(key: str, cycle_id: str, data: Change, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        _lock_device(s, tenant, key)
        row = s.get(PartCycle, (tenant, cycle_id))
        if not row or row.device_id != key:
            raise HTTPException(404, "部件周期不存在")
        if row.revision != data.revision or row.outcome != "active":
            raise HTTPException(409, "部件记录已变更，请刷新后再试")
        entry = _entry(data, data.action)
        if entry["at"] < row.details.get("last_at", row.installed) or data.hours < row.hours:
            raise HTTPException(422, "读数时间与累计小时均不能倒退")
        if data.action == "reading" and (data.order_id or data.replacement):
            raise HTTPException(422, "工单和换件只能在结束周期时登记")
        if not data.replacement and (data.replacement_part_model
                                     or data.replacement_load_class != "unknown"):
            raise HTTPException(422, "登记新件型号或负载前请先填写全新件编号")
        if data.action != "reading" and not data.note:
            raise HTTPException(422, "请注明失效、预防性更换或退役的依据")
        if data.action == "failure" and data.hours <= 0:
            raise HTTPException(422, "确认失效需要实际累计运行小时")
        if data.replacement and (data.action == "retired" or data.replacement == row.serial):
            raise HTTPException(422, "换件需填写不同的新件编号，退役不自动安装新件")
        if data.order_id:
            _check_order(s, row, data)
        row.revision += 1
        row.hours = data.hours
        row.updated = entry["recorded"]
        if data.action != "reading":
            row.outcome = data.action
            row.ended = entry["at"]
        profile = part_profile({**row.details, **data.model_dump(exclude_unset=True)})
        entry.update(profile)
        row.details = {**row.details, **profile, "history": [*row.details.get("history", []), entry],
                       "last_at": entry["at"], "order_id": data.order_id}
        # Release the active-position uniqueness constraint before inserting the replacement.
        # Both changes roll back together on validation errors.
        s.flush()
        replacement = None
        if data.replacement:
            replacement = _install(s, tenant, key, Install(component=row.component,
                                   serial=data.replacement, hours=0, at=row.ended,
                                   part_model=data.replacement_part_model,
                                   load_class=data.replacement_load_class,
                                   axis_convention=profile["axis_convention"],
                                   note=f"换下原部件，上一周期 {row.cycle_id}"))
            row.details = {**row.details, "next_cycle_id": replacement.cycle_id}
        return {"ok": True, "cycle": _public(row),
                "replacement": _public(replacement) if replacement else None}

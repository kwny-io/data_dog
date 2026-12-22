"""Tenant-scoped onboarding based only on recorded telemetry and collector heartbeats."""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from statistics import median
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ... import settings
from ...data_plane.candidate import _parse_time
from ...storage.db import session_scope
from ...storage.models import FleetDevice, FleetNode, TelemetryEventRow
from ..deps import require_tenant
from ..fleet import LEASE_SECONDS, Profile, device_key, get_device

router = APIRouter(prefix="/v1/fleet", tags=["fleet"])
_DDS_ID = re.compile(r"fleet\.(live|simulation)\.([A-Za-z0-9_.-]{1,60})")
_SERIAL = re.compile(r"[A-Za-z0-9_.-]{1,60}")
_FRESH = 60


def _nodes(s: Session, tenant: str, now: float) -> list[FleetNode]:
    return [n for n in s.query(FleetNode).filter(
        FleetNode.tenant_id == tenant, FleetNode.heartbeat > now - LEASE_SECONDS,
        FleetNode.heartbeat <= now + 5
    ).order_by(FleetNode.heartbeat.desc()) if not n.details.get("stopped")]


@router.get("/setup/sources")
def sources(tenant: str = Depends(require_tenant)):
    """Bound auto-discovery reads. The existing manual discovery covers older history."""
    now = time.time()
    with session_scope(tenant_id=tenant) as s:
        items: dict[str, dict[str, Any]] = {}
        for node in _nodes(s, tenant, now):
            key = node.details.get("dds") or ""
            match = _DDS_ID.fullmatch(key)
            if match:
                items[key] = dict(serial=match[2], source=match[1], kind="dds",
                                  node=node.node_id, at=node.heartbeat)
        t = TelemetryEventRow
        recent = (s.query(t.device_sn, t.created_at)
                  .filter(t.tenant_id == tenant, t.created_at > now - 600)
                  .order_by(t.created_at.desc()).limit(1200))
        for key, at in recent:
            if _SERIAL.fullmatch(key) and not key.startswith("fleet."):
                items.setdefault(key, dict(serial=key, kind="history", node="", at=at, source=""))
        if items:
            keys = list(items)
            for i in range(0, len(keys), 400):
                known = s.query(FleetDevice.device_id).filter(
                    FleetDevice.tenant_id == tenant, FleetDevice.device_id.in_(keys[i:i + 400]))
                for (key,) in known:
                    items.pop(key, None)
        return {"ok": True, "items": list(items.values())[:50]}


def _node_checks(spec: Profile, nodes: list[FleetNode], owner: str,
                 add: Callable[[str, str, str], None]) -> None:
    key = device_key(spec.source, spec.serial)
    matches = []
    for node in nodes:
        info = node.details
        meta = info.get("diagnostics") or {}
        if spec.channel == "dds" and info.get("dds") != key:
            continue
        if spec.channel == "mqtt":
            if not info.get("mqtt"):
                continue
            prefix = meta.get("mqtt_prefix")
            if prefix is not None and (not prefix or not spec.topic.startswith(prefix)):
                continue
        matches.append(node)
    current = next((n for n in matches if n.node_id == owner), None)
    if not matches:
        hint = (f"检查 DD_FLEET_DDS_DEVICE 是否为 {key}，并启动对应租户的采集器。"
                if spec.channel == "dds" else "检查代理地址、租户主题前缀和节点心跳。")
        add("节点匹配", "wait", "未发现匹配的在线采集节点。" + hint)
        return
    node = current or next((n for n in matches if key not in n.details.get("errors", {})),
                           matches[0])
    info = node.details
    meta = info.get("diagnostics") or {}
    add("节点匹配", "pass", f"{len(matches)} 个候选节点，检查 {node.node_id}")
    if spec.channel == "dds":
        if "sdk" in meta:
            add("Go2 SDK", "pass" if meta["sdk"] else "fail",
                "已检测到 SDK 包。" if meta["sdk"] else "在采集节点安装 Unitree SDK2 Python 和 Cyclone DDS。")
        interface = meta.get("interface")
        if meta.get("domain") == -1:
            add("DDS 域", "fail", "请将 DD_FLEET_DOMAIN 设置为设备所在的数值域编号。")
        if interface and meta.get("interfaces") and interface not in meta["interfaces"]:
            add("网卡", "fail", f"{interface} 不在节点的网卡列表中，请核对 DD_FLEET_INTERFACE。")
        elif meta:
            add("网络选择", "info", f"网卡 {interface or '自动选择'} · DDS 域 {meta.get('domain', '未知')}。"
                "请确认与目标设备同域，且只有目标设备发布 rt/lowstate。")
    else:
        if "mqtt_driver" in meta:
            add("MQTT 客户端", "pass" if meta["mqtt_driver"] else "fail",
                "已检测到驱动包。" if meta["mqtt_driver"] else "请在节点安装 paho-mqtt。")
        if not meta.get("mqtt_prefix"):
            add("主题权限", "info", "节点未上报主题前缀，请手动核对或升级采集器。")
    if not meta:
        add("节点版本", "info", "该节点未上报运行环境，升级采集器后可检查依赖。")
    if key in info.get("errors", {}):
        add("采集异常", "fail", f"{info['errors'][key]}。请查看该节点的采集日志。")
    if not current and all(len(n.details.get("devices", [])) >= n.details.get("capacity", 1)
                           for n in matches):
        add("节点容量", "wait", "匹配节点的可用槽位已满，请增加节点或调整容量。")
    if spec.enabled:
        leased = current is not None and key in info.get("devices", [])
        add("采集租约", "pass" if leased else "wait",
            "节点持有采集租约且已启动采集源。" if leased else "等待节点取得租约并启动订阅。")


def _diagnose(s: Session, tenant: str, spec: Profile, device: FleetDevice | None = None):
    from ..runtime import _state

    now = time.time()
    key = device_key(spec.source, spec.serial)
    checks: list[dict[str, str]] = []

    def add(title: str, level: str, message: str) -> None:
        checks.append({"title": title, "level": level, "message": message})

    if device is None and s.get(FleetDevice, (tenant, key)):
        add("设备编号", "fail", "该环境已有此编号，请在设备列表编辑已有设备。")
    if spec.channel == "mqtt":
        others = s.query(FleetDevice.config).filter(
            FleetDevice.tenant_id == tenant, FleetDevice.channel == "mqtt",
            FleetDevice.device_id != key)
        if not spec.topic or any(c.get("topic") == spec.topic for (c,) in others):
            add("订阅主题", "fail", "请填写本租户下未占用的独立主题。")
    compatible = False
    if _state.resolver and len(spec.firmware) <= 40:
        compatible, _ = _state.resolver.resolve(vendor="unitree", model="go2",
                                               firmware=spec.firmware, protocol_version="motor-log-v2")
    add("协议绑定", "pass" if compatible else "fail",
        f"Go2 · {spec.firmware} · motor-log-v2 可解析。固件版本需现场核对。"
        if compatible else "没有唯一匹配的 Go2 算子，请核对固件版本与算子配置。")
    try:
        if settings.device_signing() == "required":
            if spec.channel == "http":
                add("签名要求", "info", "网关要求逐事件签名，请由上报端使用 X-Device-Signature。")
            else:
                add("签名要求", "fail", "此通道暂不提供网关要求的逐事件签名，请改用带签名的 HTTP 上报。")
    except ValueError:
        add("签名要求", "fail", "请检查网关的设备签名配置。")

    if spec.channel in ("dds", "mqtt"):
        owner = device.owner if device and device.lease_until > now else ""
        _node_checks(spec, _nodes(s, tenant, now), owner, add)
    elif spec.channel == "http":
        add("上报地址", "info", f"POST /v1/fleet/collect · X-Device-Sn 为 {key}，"
            "带租户及认证头，每次提交 1 至 400 条 events。")
    else:
        add("文件模式", "info", "只导入历史记录，不判断设备在线状态。")

    preview = []
    recent: dict[str, set[float]] = {}
    skew = False
    if device:
        t = TelemetryEventRow
        records = (s.query(t.component_ref, t.metrics, t.occurred_at, t.created_at)
                   .filter(t.tenant_id == tenant, t.device_sn == key)
                   .order_by(t.occurred_at.desc(), t.event_id.desc()).limit(180))
        seen = set()
        for part, metrics, stamp, at in records:
            if (not isinstance(metrics, dict) or metrics.get("_fleet_revision") != device.revision
                    or (spec.channel != "file" and metrics.get("_fleet_replayed") != 0)):
                continue
            moment = _parse_time(stamp)
            temp = metrics.get("temperature")
            if not moment or type(temp) not in (int, float) or not math.isfinite(temp):
                continue
            ts = moment.timestamp()
            if -5 <= now - ts <= _FRESH and -5 <= now - at <= _FRESH:
                recent.setdefault(part, set()).add(ts)
            elif ts > now + 5 or at > now + 5:
                skew = True
            if part not in seen and len(preview) < 12:
                seen.add(part)
                preview.append({"component": part, "time": ts, "temperature": temp})

    if device is not None:
        if not device.enabled:
            add("采集开关", "wait", "已暂停。使用设备列表的编辑操作重新启用。")
        elif spec.channel == "file":
            add("文件预览", "pass" if preview else "wait",
                "已读取当前配置下的入库样本。" if preview else "请在详情页选择并确认导入文件。")
        elif skew:
            add("采样时间", "wait", "样本时间超前超过 5 秒，请核对设备和采集节点的时间与时区。")
        elif not recent:
            add("实时采样", "wait",
                "未收到当前版本的有效新样本，请核对采样时钟和上报端。历史导入、补传及旧配置均不算在线。")
        else:
            samples = sum(len(points) for points in recent.values())
            add("实时采样", "pass", f"近 60 秒窗口内读到 {samples} 条有效样本，涉及 {len(recent)} 个部件。")
            rates = [(len(times) - 1) / (max(times) - min(times)) for times in recent.values()
                     if len(times) >= 3]
            if rates:
                add("采样频率", "info", f"部件采样频率中位数约 {median(rates):.2f} Hz，按样本时间估算。")
            if len(recent) < 12:
                add("关节覆盖", "info", "当前窗口不足 12 个部件。若预期全机采集，请检查关节映射。")
    levels = {c["level"] for c in checks}
    state = ("issue" if "fail" in levels else "waiting" if "wait" in levels else
             "configured" if device is None else "imported" if spec.channel == "file" else "receiving")
    return {"ok": True, "id": key, "state": state, "checks": checks,
            "samples": preview, "at": now}


@router.post("/setup/check")
def preflight(spec: Profile, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        return _diagnose(s, tenant, spec.model_copy(update={"enabled": False}))


@router.get("/devices/{key}/connection")
def connection(key: str, tenant: str = Depends(require_tenant)):
    with session_scope(tenant_id=tenant) as s:
        row = get_device(s, tenant, key)
        spec = Profile(serial=row.serial, source=row.source, channel=row.channel,
                       topic=row.config.get("topic", ""), firmware=row.config["firmware"],
                       enabled=bool(row.enabled), revision=row.revision)
        return _diagnose(s, tenant, spec, row)

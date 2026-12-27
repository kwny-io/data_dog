"""Read-only host and tenant collector snapshots for the management console."""

from __future__ import annotations

import ctypes
import hashlib
import math
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from ..storage import db
from ..storage.models import FleetNode

_NODE_LIMIT = 200
_PROBE_ERRORS = (OSError, ValueError, IndexError, KeyError, AttributeError, OverflowError)


def _cpu_ticks() -> tuple[int, int]:
    """Return cumulative total and idle ticks. No sleeps in the request path."""
    if sys.platform == "win32":
        idle, kernel, user = (ctypes.c_uint64() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            raise OSError
        # Windows kernel time includes idle time.
        return kernel.value + user.value, idle.value
    if sys.platform.startswith("linux"):
        with Path("/proc/stat").open(encoding="ascii") as stream:
            fields = stream.readline().split()
        if fields[0] != "cpu" or len(fields) < 5:
            raise ValueError
        # guest and guest_nice are already counted in user and nice.
        ticks = [int(field) for field in fields[1:9]]
        return sum(ticks), sum(ticks[3:5])
    raise OSError


class _CpuSampler:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._previous: tuple[float, int, int] | None = None
        self._percent: float | None = None

    def sample(self) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            previous = self._previous
            if previous is None or now - previous[0] >= 0.25:
                try:
                    total, idle = _cpu_ticks()
                except _PROBE_ERRORS:
                    self._previous = None
                    self._percent = None
                    return {"percent": None, "pending": False}
                self._previous = now, total, idle
                self._percent = None
                if previous is not None:
                    elapsed, rest = total - previous[1], idle - previous[2]
                    if elapsed > 0 and 0 <= rest <= elapsed:
                        self._percent = round(100 * (elapsed - rest) / elapsed, 1)
            return {"percent": self._percent, "pending": self._percent is None}


_cpu = _CpuSampler()


def _proc_kib(path: str) -> dict[str, int]:
    values = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        key, _, value = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "VmRSS"}:
            values[key] = int(value.split()[0]) * 1024
    return values


def _memory_bytes() -> tuple[int, int]:
    if sys.platform == "win32":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64),
                ("available", ctypes.c_uint64),
                ("other", ctypes.c_uint64 * 5),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError
        return status.total, status.available
    info = _proc_kib("/proc/meminfo")
    return info["MemTotal"], info["MemAvailable"]


def _rss_bytes() -> int:
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", ctypes.c_uint32),
                ("faults", ctypes.c_uint32),
                ("peak", ctypes.c_size_t),
                ("working_set", ctypes.c_size_t),
                ("other", ctypes.c_size_t * 6),
            ]

        counters = Counters()
        counters.size = ctypes.sizeof(counters)
        if not ctypes.windll.kernel32.K32GetProcessMemoryInfo(
            ctypes.c_void_p(-1), ctypes.byref(counters), counters.size
        ):
            raise OSError
        return counters.working_set
    return _proc_kib("/proc/self/status")["VmRSS"]


def _disk_bytes() -> tuple[int, int]:
    directory = Path(os.environ.get("DD_ADMIN_DIR", ""))
    if not directory.is_absolute():
        raise ValueError
    usage = shutil.disk_usage(directory)
    return usage.total, usage.free


def _capacity(read: Callable[[], tuple[int, int]]) -> dict[str, Any] | None:
    try:
        total, free = read()
        if total > 0 and 0 <= free <= total:
            return {
                "total_bytes": total,
                "available_bytes": free,
                "percent": round(100 * (total - free) / total, 1),
            }
    except _PROBE_ERRORS:
        pass
    return None


def _process() -> dict[str, Any]:
    from .runtime import _STARTED_AT

    try:
        rss = _rss_bytes()
    except _PROBE_ERRORS:
        rss = None
    return {
        "pid": os.getpid(),
        "uptime_seconds": max(0, int(time.time() - _STARTED_AT)),
        "rss_bytes": rss,
        "cpu_seconds": round(time.process_time(), 2),
        "python_threads": threading.active_count(),
    }


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**53 else None


def _age(now: float, stamp: Any) -> int | None:
    if type(stamp) in (float, int) and 0 < stamp <= now and math.isfinite(stamp):
        return int(now - stamp)
    return None


def _collectors(rows: Sequence[FleetNode], tenant: str, now: float) -> dict[str, Any]:
    nodes = []
    seen: set[str] = set()
    for row in rows[:_NODE_LIMIT]:
        details = row.details if isinstance(row.details, dict) else {}
        stable = details.get("spool_id")
        stable = stable if isinstance(stable, str) and stable else row.node_id
        if stable in seen:
            continue
        seen.add(stable)
        # Worker IDs may embed a host name, a path or a user-supplied secret.
        alias = hashlib.sha256(f"{tenant}\0{stable}".encode()).hexdigest()[:10]
        age = _age(now, row.heartbeat)
        if details.get("stopped"):
            state = "stopped"
        elif age is None:
            state = "unknown"
        else:
            state = "online" if age < 30 else "offline"
        pending = _count(details.get("backlog"))
        used = _count(details.get("spool_used_bytes"))
        limit = _count(details.get("spool_limit_bytes")) or None
        quarantine = _count(details.get("quarantined"))
        oldest = _age(now, details.get("oldest_pending")) if pending else None
        issues = []
        if state == "online":
            if limit and used is not None and used * 10 >= limit * 8:
                issues.append("缓存占用达到 80%")
            if oldest is not None and oldest >= 300:
                issues.append("积压超过 5 分钟")
            if quarantine:
                issues.append("存在隔离记录")
            if _count(details.get("dropped")) or _count(details.get("quarantine_evicted")):
                issues.append("运行期间有丢弃")
            if details.get("errors"):
                issues.append("采集异常")
            if details.get("waiting_for_lease"):
                issues.append("等待设备租约")
        nodes.append(
            {
                "id": alias,
                "state": state,
                "heartbeat_age_seconds": age,
                "backlog": pending,
                "oldest_age_seconds": oldest,
                "quarantined": quarantine,
                "used_bytes": used,
                "limit_bytes": limit,
                "issues": issues,
            }
        )
    online = [node for node in nodes if node["state"] == "online"]
    truncated = len(rows) > _NODE_LIMIT
    complete = online and not truncated and all(n["backlog"] is not None for n in online)
    return {
        "nodes": nodes,
        "online": len(online),
        "truncated": truncated,
        "online_backlog": sum(n["backlog"] for n in online) if complete else None,
    }


def _probe(tenant: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    start = time.perf_counter()
    database: dict[str, Any] = {"available": False, "engine": None, "latency_ms": None}
    collectors = None
    try:
        engine = db.get_engine()
        dialect = engine.dialect.name
        if dialect not in {"sqlite", "postgresql"}:
            raise ValueError
        database["engine"] = dialect
        # A SQLite connect would otherwise create a missing database.
        filename = engine.url.database
        if (
            dialect == "sqlite"
            and filename not in (None, "", ":memory:")
            and not Path(filename).is_file()
        ):
            raise FileNotFoundError
        with db.session_scope(tenant_id=tenant) as session:
            if session.scalar(text("SELECT 1")) != 1:
                raise ValueError
            database.update(
                available=True, latency_ms=round((time.perf_counter() - start) * 1000, 2)
            )
            rows = session.scalars(
                select(FleetNode)
                .where(FleetNode.tenant_id == tenant)
                .order_by(FleetNode.heartbeat.desc(), FleetNode.node_id)
                .limit(_NODE_LIMIT + 1)
            ).all()
            collectors = _collectors(rows, tenant, time.time())
    except Exception:
        # Preserve a successful connectivity check if only the node query failed.
        # Database exceptions may contain DSNs, credentials or filesystem paths.
        collectors = None
        if not database["available"]:
            database["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
    return database, collectors


def snapshot(tenant: str) -> dict[str, Any]:
    cpu = _cpu.sample()
    memory = _capacity(_memory_bytes)
    disk = _capacity(_disk_bytes)
    process = _process()
    database, collectors = _probe(tenant)
    alerts: list[dict[str, str]] = []

    def alert(code: str, message: str, level: str = "warning") -> None:
        alerts.append({"code": code, "message": message, "level": level})

    for code, title, value in (
        ("cpu", "CPU", cpu),
        ("memory", "内存", memory),
        ("disk", "磁盘", disk),
    ):
        percent = value["percent"] if value else None
        if percent is None:
            if not (code == "cpu" and cpu["pending"]):
                alert(code, f"{title} 指标不可用，请检查系统读取权限。")
        elif percent >= (80 if code == "disk" else 90):
            severity = "critical" if code != "cpu" and percent >= 95 else "warning"
            alert(code, f"{title} 占用已达 {percent}%。", severity)
    if not database["available"]:
        alert("database", "数据库连接失败，请检查服务状态和连接配置。", "critical")
    elif database["latency_ms"] >= 1000:
        alert("latency", "数据库探测达到 1 秒，请检查连接池与数据库负载。")
    if collectors is None:
        if database["available"]:
            alert("collectors", "采集节点读取失败，请检查表结构及访问权限。")
    else:
        if collectors["truncated"]:
            alert("truncated", "仅检查最近 200 条节点心跳，未统计全部队列。")
        offline = sum(n["state"] != "online" for n in collectors["nodes"])
        issues = sum(bool(n["issues"]) for n in collectors["nodes"])
        if offline:
            alert("offline", f"{offline} 个采集节点未在线，请核对心跳与启停状态。")
        if issues:
            alert("queue", f"{issues} 个在线节点存在采集或队列异常，请查看采集与队列。")
    partial = (
        cpu["pending"] or process["rss_bytes"] is None or not collectors or not collectors["nodes"]
    )
    if collectors and any(
        any(
            node[field] is None for field in ("backlog", "quarantined", "used_bytes", "limit_bytes")
        )
        or (node["backlog"] and node["oldest_age_seconds"] is None)
        for node in collectors["nodes"]
    ):
        partial = True
    if any(a["level"] == "critical" for a in alerts):
        status = "critical"
    elif alerts:
        status = "warning"
    else:
        status = "partial" if partial else "healthy"
    return {
        "ok": True,
        "at": int(time.time()),
        "status": status,
        "alerts": alerts,
        "cpu": {**cpu, "logical_cores": os.cpu_count()},
        "memory": memory,
        "disk": disk,
        "process": process,
        "database": database,
        "collectors": collectors,
    }

"""只读遥测容量规划。默认纯离线，详见 docs/pilot-capacity.md。"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from contextlib import closing
from fractions import Fraction
from typing import Any
from urllib.parse import urlsplit

# Match FleetSpool.append without importing the application or loading its configuration.
_MIN_CHARGE = 256
_MAX_EVENT = 256 * 1024
_PG_ENV = "DD_CAPACITY_PG_URL"

# Ordinary tables have storage of their own. Partitioned parents do not.
# UNION deduplicates OIDs even for an inheritance graph with multiple paths.
_SIZE_SQL = """
WITH RECURSIVE relations(oid) AS (
    SELECT c.oid FROM pg_catalog.pg_class AS c
    WHERE c.oid = pg_catalog.to_regclass('public.telemetry_events')
      AND c.relkind IN ('r', 'p')
    UNION
    SELECT child.inhrelid FROM pg_catalog.pg_inherits AS child
    JOIN relations AS parent ON child.inhparent = parent.oid
)
SELECT c.relkind,
       CASE WHEN c.relkind = 'r' THEN pg_catalog.pg_table_size(c.oid) END,
       CASE WHEN c.relkind = 'r' THEN pg_catalog.pg_indexes_size(c.oid) END
FROM relations AS r LEFT JOIN pg_catalog.pg_class AS c ON c.oid = r.oid
"""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Unrecognized arguments may include a connection URL. Never echo them.
        raise ValueError("参数不完整或含未知选项，请查看 --help。")


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = _Parser(
        description="估算遥测与断网缓存容量，默认不连接数据库。",
        allow_abbrev=False,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--devices", default="1", help="同一采样配置的设备数")
    parser.add_argument("--joints", default="12", help="每帧上报的关节数")
    parser.add_argument("--hz", default="5", help="每台每秒保留的帧数")
    parser.add_argument("--online-hours", default="24", help="每天在线小时数，最大 24")
    parser.add_argument("--retention-days", default="30", help="原始遥测留存天数")
    parser.add_argument("--row-bytes", help="实测平均每条遥测的逻辑字节数")
    parser.add_argument("--disk-row-bytes", help="实测表及索引合计的平均每行物理字节数")
    parser.add_argument("--offline-minutes", default="10", help="断网期间仍在采样的分钟数")
    parser.add_argument("--spool-event-bytes", help="序列化后单条缓存事件字节数，最高 256 KiB")
    parser.add_argument("--postgres", action="store_true", help=f"只读检查 {_PG_ENV} 指定的库")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    for key in (
        "devices",
        "joints",
        "retention_days",
        "row_bytes",
        "disk_row_bytes",
        "spool_event_bytes",
    ):
        raw = getattr(args, key)
        if raw is not None:
            if not re.fullmatch(r"[0-9]{1,12}", raw) or int(raw) < 1:
                raise ValueError(f"--{key.replace('_', '-')} 需要不超过 12 位的正整数。")
            setattr(args, key, int(raw))

    for key in ("hz", "online_hours", "offline_minutes"):
        raw = getattr(args, key)
        option = "--" + key.replace("_", "-")
        if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", raw):
            raise ValueError(f"{option} 需要非负数，整数最多 9 位，小数最多 6 位。")
        value = Fraction(raw)
        if key != "offline_minutes" and not value:
            raise ValueError(f"{option} 必须大于 0。")
        setattr(args, key, value)
    if args.online_hours > 24:
        raise ValueError("--online-hours 不能超过 24。")
    if args.spool_event_bytes is not None and args.spool_event_bytes > _MAX_EVENT:
        raise ValueError("--spool-event-bytes 超过采集器单条上限 256 KiB。")
    return args


def _bytes(count: int, size: int | None) -> int | None:
    if not count:
        return 0
    return None if size is None else count * size


def _number(value: Fraction) -> int | float:
    return value.numerator if value.denominator == 1 else float(value)


def estimate(args: argparse.Namespace) -> dict[str, Any]:
    """Round up whole frames per device before multiplying by joints and devices."""
    per_frame = args.devices * args.joints
    daily = per_frame * math.ceil(args.hz * args.online_hours * 3600)
    retained = daily * args.retention_days
    offline = per_frame * math.ceil(args.hz * args.offline_minutes * 60)
    event_size = args.spool_event_bytes
    charge = max(event_size, _MIN_CHARGE) if event_size is not None else None
    return {
        "inputs": {
            "devices": args.devices,
            "joints": args.joints,
            "hz": _number(args.hz),
            "online_hours": _number(args.online_hours),
            "retention_days": args.retention_days,
            "row_bytes": args.row_bytes,
            "disk_row_bytes": args.disk_row_bytes,
            "offline_minutes": _number(args.offline_minutes),
            "spool_event_bytes": event_size,
        },
        "telemetry": {
            "events_per_second": _number(per_frame * args.hz),
            "events_per_day": daily,
            "retained_events": retained,
            "daily_logical_bytes": _bytes(daily, args.row_bytes),
            "retained_logical_bytes": _bytes(retained, args.row_bytes),
            "retained_disk_bytes_estimate": _bytes(retained, args.disk_row_bytes),
        },
        "offline": {
            "events": offline,
            "serialized_bytes": _bytes(offline, event_size),
            "quota_floor_bytes": offline * _MIN_CHARGE,
            "quota_bytes_estimate": _bytes(offline, charge),
        },
    }


def _postgres_sizes() -> dict[str, Any]:
    """Only the explicit --postgres path reads this environment variable."""
    url = os.environ.get(_PG_ENV, "").strip()
    if url.startswith("postgresql+psycopg://"):
        url = "postgresql://" + url.removeprefix("postgresql+psycopg://")
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in ("postgresql", "postgres") and parts.hostname and parts.path.strip("/")
        )
    except ValueError:
        valid = False
    if not valid:
        return {"status": "unavailable", "error": f"请在 {_PG_ENV} 中指定 PostgreSQL 主机和库名。"}

    try:
        import psycopg
    except ImportError:
        return {
            "status": "unavailable",
            "error": "缺少 PostgreSQL 驱动，请安装项目 postgres 依赖。",
        }

    try:
        with closing(
            psycopg.connect(
                url,
                connect_timeout=5,
                options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000",
            )
        ) as conn:
            conn.read_only = True
            try:
                rows = conn.execute(_SIZE_SQL).fetchall()
            finally:
                conn.rollback()
    except Exception:
        # A driver error may contain credentials, host names or certificate paths.
        return {"status": "unavailable", "error": "读取失败，请检查连接配置、权限和超时。"}

    if not rows:
        return {"status": "unavailable", "error": "未找到 public.telemetry_events 普通表或分区表。"}
    table_bytes = index_bytes = stored = 0
    for kind, data, indexes in rows:
        if kind == "p":
            continue
        if kind != "r" or data is None or indexes is None:
            return {"status": "unavailable", "error": "表或分区大小不完整，未报告部分合计。"}
        table_bytes += data
        index_bytes += indexes
        stored += 1
    return {
        "status": "measured",
        "storage_tables": stored,
        "table_bytes": table_bytes,
        "index_bytes": index_bytes,
        "total_bytes": table_bytes + index_bytes,
    }


def _size(value: int | None) -> str:
    if value is None:
        return "未知"
    for unit, power in (("TiB", 4), ("GiB", 3), ("MiB", 2), ("KiB", 1)):
        if value >= 1024**power:
            return f"{value:,} B（约 {value / 1024**power:,.2f} {unit}）"
    return f"{value} B"


def _human(report: dict[str, Any]) -> str:
    args, telemetry, offline, pg = (
        report[key] for key in ("inputs", "telemetry", "offline", "postgres")
    )
    lines = [
        f"遥测容量估算  {args['devices']} 台 × {args['joints']} 关节 × {args['hz']} Hz"
        f"  每天在线 {args['online_hours']} 小时，留存 {args['retention_days']} 天",
        f"采样时每秒 {telemetry['events_per_second']:,} 条，每天 {telemetry['events_per_day']:,} 条，"
        f"留存 {telemetry['retained_events']:,} 条",
        f"每天逻辑量  {_size(telemetry['daily_logical_bytes'])}",
        f"留存逻辑量  {_size(telemetry['retained_logical_bytes'])}",
        f"留存表和索引物理量估算  {_size(telemetry['retained_disk_bytes_estimate'])}",
        f"断网持续采样 {args['offline_minutes']} 分钟  {offline['events']:,} 条",
        f"序列化负载  {_size(offline['serialized_bytes'])}",
        f"缓存配额下限  {_size(offline['quota_floor_bytes'])}，"
        f"按给定事件大小估算  {_size(offline['quota_bytes_estimate'])}",
        "每条事件至少占用 256 B 缓存配额。磁盘还需另计日志、备份和预留空间。",
    ]
    if pg["status"] == "measured":
        lines.extend(
            [
                f"PostgreSQL 当前全表实测（含分区，共 {pg['storage_tables']} 张存储表，跨租户）",
                f"表  {_size(pg['table_bytes'])}，索引  {_size(pg['index_bytes'])}，"
                f"合计  {_size(pg['total_bytes'])}",
            ]
        )
    elif pg["status"] == "unavailable":
        lines.append(f"PostgreSQL 实测未知。{pg['error']}")
    else:
        lines.append("未连接 PostgreSQL。缺少单行字节输入时，对应空间未知。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = _parse(argv)
    except ValueError as exc:
        if "--json" in argv:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"参数错误。{exc}", file=sys.stderr)
        return 2

    report = estimate(args)
    report["postgres"] = _postgres_sizes() if args.postgres else {"status": "not_requested"}
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _human(report))
    return 1 if report["postgres"]["status"] == "unavailable" else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())

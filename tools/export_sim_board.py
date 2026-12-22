"""从本地 SQLite 只读导出单租户仿真看板，需已安装 web 依赖。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from data_dog.service.routes.forecast import summarize_forecasts
from data_dog.storage import repository as repo

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--db", type=Path, default=ROOT / "data_dog.db")
    parser.add_argument("--out", type=Path, default=ROOT / "artifacts" / "simulation-board.html")
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html":
        parser.error("输出文件应以 .html 结尾")
    uri = args.db.resolve(strict=True).as_uri() + "?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    with Session(engine) as session:
        logs = repo.list_run_logs(session, tenant_id=args.tenant, limit=200)
        rows = repo.recent_telemetry(session, tenant_id=args.tenant, limit=2000)
    fields = ("run_id", "candidate_id", "created_at", "duration_ms", "status")
    usage_fields = ("total_tokens", "prompt_tokens", "completion_tokens", "cost_estimated",
                    "cost_usd", "duration_ms", "phases_ms")
    runs = [{**{k: log[k] for k in fields},
             "usage": {k: (log["usage"] or {}).get(k) for k in usage_fields}} for log in logs]
    forecast = summarize_forecasts(rows)
    devices: dict[str, str] = {}
    for item in forecast["items"]:
        item["device_sn"] = devices.setdefault(item["device_sn"], f"仿真设备 {len(devices) + 1}")
    data = json.dumps({"runs": runs, "forecast": forecast}, allow_nan=False).encode()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["node", "scripts/export-sim-board.mjs", str(args.out.resolve())],
                   input=data, cwd=ROOT / "web", check=True)
    print(args.out, len(runs), "runs,", len(forecast["items"]), "signals")


if __name__ == "__main__":
    main()

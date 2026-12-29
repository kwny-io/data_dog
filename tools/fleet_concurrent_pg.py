"""Run paced synthetic fleet traffic on a disposable, loopback-only PostgreSQL 16 cluster."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if __package__:
    from . import fleet_concurrent as load
    from . import ready_deploy as pg
else:
    import fleet_concurrent as load
    import ready_deploy as pg


@contextmanager
def _local_only(drill: pg.Drill, seconds: int):
    """Drop libpq overrides such as PGHOSTADDR/PGSERVICE before the first application import."""
    # Never rebuild the entire process environment. On Windows reassigning an
    # inherited empty variable deletes it for child processes (e.g. Git config).
    # _sandbox owns DD_* and DATA_DOG_*; only the client and local paths need
    # isolation here. The server and migrations use Drill's private environment.
    local = {"HOME", "TEMP", "TMP", "TMPDIR", "PYTHON_DOTENV_DISABLED"}
    overrides = {k: v for k, v in drill.env.items() if k.startswith("PG") or k in local}
    keys = {k for k in os.environ if k.upper().startswith("PG")} | overrides.keys()
    saved = {k: os.environ[k] for k in keys if k in os.environ}
    try:
        for key in keys - overrides.keys():
            del os.environ[key]
        os.environ.update(overrides)
        with load.stress._sandbox(drill.temp, max(60_000, seconds * load._BATCH)):
            port = drill.env["PGPORT"]
            password = drill.passwords[pg.APP]
            url = f"postgresql+psycopg://{pg.APP}:{password}@127.0.0.1:{port}/pilot"
            os.environ["DD_DATABASE_URL"] = url
            yield url
    finally:
        for key in keys - saved.keys():
            os.environ.pop(key, None)
        os.environ.update(saved)


def _exercise(args, drill: pg.Drill, url: str, report: dict[str, Any]) -> None:
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from data_dog.storage import db

    tenant = f"rehearsal-{args.devices}"

    class Sessions:
        def __call__(self):
            return db.session_scope(tenant_id=tenant)

        begin = __call__

    sessions = Sessions()
    # Refuse a cached engine from a caller, before even opening a connection.
    pg.require(db.get_engine().url == make_url(url))
    try:
        with sessions() as s:
            identity = s.execute(text("""
                SELECT current_user, current_database(), inet_server_port(),
                       row_security_active('fleet_devices'), row_security_active('telemetry_events')
            """)).one()
            pg.require(tuple(identity) == (pg.APP, "pilot", int(drill.env["PGPORT"]), True, True))
            pg.require(s.scalar(text("SELECT count(*) FROM fleet_devices")) == 0)

        report["stage"] = "measure"
        start = time.monotonic()
        result = load._measure(sessions, args.devices, args.seconds, args.readers,
                               tenant=tenant, live_clock=args.live_clock)
        report.update(result, database="temporary_postgresql", elapsed=round(time.monotonic() - start, 3))
        report["stage"] = "audit"
        with sessions() as s:
            unique, total = s.execute(text("""
                SELECT count(DISTINCT event_id), count(*) FROM telemetry_events WHERE tenant_id=:tenant
            """), {"tenant": tenant}).one()
        report["unique"] = unique
        report["integrity"] = result["integrity"] and unique == total == result["expected"]
        report["ok"] = report["integrity"] and result["ok"]
    finally:
        db.reset_engine()


def _run(args, report: dict[str, Any]) -> None:
    if not (2 <= args.seconds <= 3600 and 1 <= args.readers <= 4):
        raise ValueError("seconds 2..3600, readers 1..4")
    # This is a standalone CLI. Never borrow a service process's gateway, rate or state stores.
    if "data_dog.plane_runtime" in sys.modules or "data_dog.state.factory" in sys.modules:
        raise RuntimeError("run this tool in a fresh process")
    pg_bin = args.pg_bin.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="fleet-concurrent-pg-") as folder:
        drill = pg.Drill(pg_bin, Path(folder))
        report["stage"] = "start_postgres"
        with drill.cluster() as version:
            report.update(version=version, db_role=pg.APP, stage="bootstrap")
            drill.bootstrap()
            report["stage"] = "upgrade"
            report["revision"] = drill.upgrade()
            report["stage"] = "isolation"
            with _local_only(drill, args.seconds) as url:
                _exercise(args, drill, url, report)
            report["stage"] = "cleanup"
    report["stage"] = "complete"


def main(argv=None) -> int:
    parser = load.stress._Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--pg-bin", type=Path, required=True, help="PostgreSQL 16 bin directory")
    parser.add_argument("--devices", type=int, choices=(1, 3, 10), default=3)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--readers", type=int, default=2)
    parser.add_argument("--live-clock", action="store_true",
                        help="use current UTC samples and require all 12 joints in each final snapshot")
    report = {"ok": False, "stage": "prerequisites", "source": "synthetic"}
    try:
        args = parser.parse_args(argv)
        report["live_clock"] = args.live_clock
        _run(args, report)
    except Exception as exc:
        # Never echo invalid arguments, subprocess output or connection strings.
        report.update(ok=False, error_type=type(exc).__name__)
    print(json.dumps(report, allow_nan=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

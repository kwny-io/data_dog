"""Rehearse pilot upgrades and restores on synthetic data in a private PostgreSQL 16 cluster."""

import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "deploy" / "pilot"
PREVIOUS = "cd34bb579ae2"
TABLES = ("fleet_devices", "telemetry_events", "alerts", "fleet_orders", "audit_log")
ADMIN, OWNER, APP = "pilot_admin", "pilot_migrator", "pilot_app"


def require(condition):
    if not condition:
        raise ValueError("pilot rehearsal check failed")


def check_template(template):
    """Guard the bootstrap, service roles and dependency chain used in the rehearsal."""
    services = template["services"]
    db, migrate, api = (services[key] for key in ("db", "migrate", "api"))
    require(db["image"] == "postgres:16-alpine")
    require(db["environment"]["POSTGRES_USER"] == ADMIN)
    require(db["environment"]["POSTGRES_DB"] == "pilot")
    require("./deploy/pilot/01-roles.sql:/docker-entrypoint-initdb.d/01-roles.sql:ro" in db["volumes"])
    require(migrate["command"] == ["python", "/opt/pilot/migrate.py"])
    require("./deploy/pilot/migrate.py:/opt/pilot/migrate.py:ro" in migrate["volumes"])
    require(migrate["image"] == api["image"])
    require(migrate["depends_on"]["db"]["condition"] == "service_healthy")
    for service, role in ((migrate, OWNER), (api, APP), (services["collector"], APP)):
        env = service["environment"]
        require(env["DD_DATABASE_URL"].startswith(f"postgresql+psycopg://{role}:"))
        require(env["DD_DATABASE_URL"].endswith("@db:5432/pilot"))
        require(env["DD_AUTO_MIGRATE"] == "0")
        if role == APP:
            require(service["depends_on"]["migrate"]["condition"] == "service_completed_successfully")
    require(template["networks"]["storage"]["internal"] is True)
    require(not any(s.get("ports") for n, s in services.items() if n != "caddy"))
    require(services["web"]["environment"]["DD_WEB_ALLOW_ANONYMOUS"] == "0")


class Drill:
    def __init__(self, pg_bin, temp):
        self.bin = pg_bin
        self.temp = temp
        self.data = temp / "pg"
        self.passwords = {role: secrets.token_hex(24) for role in (ADMIN, OWNER, APP)}
        allowed = {"SYSTEMROOT", "COMSPEC", "WINDIR", "PATH", "PATHEXT", "LD_LIBRARY_PATH"}
        self.env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        self.env.update(
            TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), HOME=str(temp),
            PGHOST="127.0.0.1", PGCONNECT_TIMEOUT="5", PGCLIENTENCODING="UTF8",
            PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
            PYTHON_DOTENV_DISABLED="1", DD_PROJECT_ROOT=str(ROOT), DD_DATA_DIR=str(temp),
            OPENBLAS_NUM_THREADS="1",
        )

    def run(self, tool, *args, role=ADMIN, extra=None, data=None):
        env = self.env.copy()
        if role:
            env.update(PGUSER=role, PGPASSWORD=self.passwords[role])
        env.update(extra or {})
        exe = sys.executable if tool == "python" else self.bin / (tool + (".exe" if os.name == "nt" else ""))
        # Windows can pass piped pg_ctl handles to the detached server and block communicate().
        stream = subprocess.DEVNULL if tool == "pg_ctl" else subprocess.PIPE
        result = subprocess.run(
            [str(exe), *args], env=env, cwd=ROOT, stdout=stream, stderr=stream, check=True,
            input=data, stdin=subprocess.DEVNULL if data is None else None, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.stdout

    def sql(self, stmt, db="pilot", role=ADMIN, extra=None):
        out = self.run("psql", "-XqAtw", "-v", "ON_ERROR_STOP=1", "-d", db,
                       data=stmt.encode("utf8"), role=role, extra=extra)
        return out.decode("utf8").strip()

    @contextmanager
    def cluster(self):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.env["PGPORT"] = str(free.getsockname()[1])
        secret = self.temp / "bootstrap"
        secret.write_text(self.passwords[ADMIN], encoding="ascii")
        self.run("initdb", "-D", self.data, "-U", ADMIN, "--no-locale", "-E", "UTF8",
                 "-A", "scram-sha-256", "--pwfile", secret, role=None)
        secret.unlink()
        opts = (f"-h 127.0.0.1 -p {self.env['PGPORT']} -c shared_buffers=16MB "
                "-c max_connections=20 -c unix_socket_directories=")
        try:
            self.run("pg_ctl", "-D", self.data, "-l", self.temp / "pg.log",
                     "-w", "-t", "60", "-o", opts, "start", role=None)
            require(Path(self.sql("SHOW data_directory;", "postgres")).resolve() == self.data.resolve())
            version = self.sql("SHOW server_version;", "postgres")
            require(version.startswith("16."))
            yield version
        finally:
            if (self.data / "postmaster.pid").is_file():
                self.run("pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop", role=None)

    def bootstrap(self):
        self.sql("CREATE DATABASE pilot TEMPLATE template0;", "postgres")
        self.sql((PILOT / "01-roles.sql").read_text(encoding="utf-8-sig"), extra={
            "PILOT_DB_MIGRATOR_PASSWORD": self.passwords[OWNER],
            "PILOT_DB_APP_PASSWORD": self.passwords[APP],
        })
        url = f"postgresql+psycopg://{OWNER}:{self.passwords[OWNER]}@127.0.0.1:{self.env['PGPORT']}/pilot"
        self.migration_env = {"DD_DATABASE_URL": url}
        self.run("python", "-m", "alembic", "upgrade", PREVIOUS, role=None, extra=self.migration_env)
        self.sql("""
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pilot_app;
            REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM pilot_app;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO pilot_app;
        """, role=OWNER)
        self.sql((PILOT / "ready_deploy_seed.sql").read_text(encoding="utf-8-sig"))

    def upgrade(self):
        self.run("python", PILOT / "migrate.py", role=None, extra=self.migration_env)
        heads = self.run("python", "-m", "alembic", "heads", role=None).decode().strip().splitlines()
        require(len(heads) == 1)
        head = heads[0].split()[0]
        require(head != PREVIOUS)
        self.sql("""
            BEGIN;
            SET LOCAL app.tenant_id = 'north';
            INSERT INTO fleet_schedules
              (tenant_id,device_id,component,due,interval_days,lead_days,enabled,revision,order_id)
            VALUES ('north','dog','knee',86400,30,2,1,1,'repair');
            COMMIT;
        """, role=APP)
        return head

    def inspect(self, db, revision):
        # Check actual scoped rows as pilot_app and complete rows as cluster admin.
        require(self.sql("SELECT version_num FROM alembic_version;", db, APP) == revision)
        upgraded = revision != PREVIOUS
        require(self.sql("SELECT to_regclass('public.fleet_schedules') IS NOT NULL;", db)
                == ("t" if upgraded else "f"))
        require(self.sql("""
            SELECT NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
              AND NOT has_schema_privilege(current_user, 'public', 'CREATE')
              AND NOT has_table_privilege(current_user, 'alembic_version', 'INSERT,UPDATE,DELETE')
              AND has_table_privilege(current_user, 'fleet_orders', 'UPDATE')
              FROM pg_roles WHERE rolname=current_user;
        """, db, APP) == "t")
        tables = (*TABLES, "fleet_schedules") if upgraded else TABLES
        reads = " UNION ALL ".join(
            f"SELECT '{name}' AS name, tenant_id, to_jsonb(t) AS body FROM {name} t"
            for name in tables
        )
        statement = f"SELECT json_agg(v ORDER BY name,tenant_id) FROM ({reads}) v;"
        rows = json.loads(self.sql(statement, db))
        expected = [(name, tenant) for name in TABLES for tenant in ("north", "south")]
        if upgraded:
            expected.append(("fleet_schedules", "north"))
        require(sorted((row["name"], row["tenant_id"]) for row in rows) == sorted(expected))
        for tenant in ("north", "south"):
            visible = self.sql(f"SET app.tenant_id='{tenant}';" + statement, db, APP)
            require(json.loads(visible) == [r for r in rows if r["tenant_id"] == tenant])
        return rows

    def backup(self, version):
        archive = self.temp / f"{version}.dump"
        self.run("pg_dump", "-w", "-Fc", "-d", "pilot", "-f", archive)
        blob = archive.read_bytes()
        require(blob.startswith(b"PGDMP"))
        self.run("pg_restore", "--list", archive)
        return archive, hashlib.sha256(blob).hexdigest()

    def restore(self, target, snapshot, revision, expected):
        archive, digest = snapshot
        require(target in ("pilot_recovered", "pilot_rollback"))
        blob = archive.read_bytes()
        require(hashlib.sha256(blob).hexdigest() == digest)
        start = time.monotonic()
        self.sql(f"CREATE DATABASE {target} TEMPLATE template0;", "postgres")
        self.sql(f"REVOKE ALL ON DATABASE {target} FROM PUBLIC;"
                 f"GRANT CONNECT ON DATABASE {target} TO pilot_app, pilot_migrator;", "postgres")
        self.run("pg_restore", "-w", "--single-transaction", "--exit-on-error", "-d", target, archive)
        require(self.inspect(target, revision) == expected)
        return {"revision": revision, "sha256": digest, "archive_bytes": len(blob),
                "verified_rows": len(expected), "seconds": round(time.monotonic() - start, 3)}


def rehearse(pg_bin, report):
    report["stage"] = "pilot_template"
    check_template(yaml.safe_load((ROOT / "compose.pilot.yaml").read_text(encoding="utf8")))
    report["stage"] = "start_postgres"
    with tempfile.TemporaryDirectory(prefix="dd-ready-") as folder:
        drill = Drill(pg_bin, Path(folder))
        with drill.cluster() as version:
            report["postgres"] = version
            report["stage"] = "previous_release"
            drill.bootstrap()
            before = drill.inspect("pilot", PREVIOUS)
            old_archive = drill.backup(PREVIOUS)
            report["stage"] = "upgrade"
            head = drill.upgrade()
            after = drill.inspect("pilot", head)
            require([row for row in after if row["name"] in TABLES] == before)
            report["stage"] = "recovery"
            report["recovery"] = drill.restore("pilot_recovered", drill.backup(head), head, after)
            report["stage"] = "rollback"
            report["rollback"] = drill.restore("pilot_rollback", old_archive, PREVIOUS, before)
            report["stage"] = "source_unchanged"
            require(drill.inspect("pilot", head) == after)
            report["stage"] = "cleanup"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--pg-bin", type=Path, required=True, help="PostgreSQL 16 bin directory")
    args = parser.parse_args(argv)
    start = time.monotonic()
    report = {"ok": False, "source": "synthetic", "stage": "prerequisites"}
    try:
        rehearse(args.pg_bin.resolve(strict=True), report)
    except Exception as exc:
        # Never include tool output, connection strings, environment or credentials.
        report["error"] = type(exc).__name__
    else:
        report.update(ok=True, stage="complete")
    report["elapsed_seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

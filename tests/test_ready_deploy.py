"""Offline failure cases for the synthetic PostgreSQL release rehearsal."""

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ready_deploy", ROOT / "tools/ready_deploy.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def test_pilot_template_includes_isolated_upgrade_contract():
    tool.check_template(yaml.safe_load((ROOT / "compose.pilot.yaml").read_text(encoding="utf8")))


@pytest.mark.parametrize("change", ("published_db", "login", "migrator", "auto", "dependency", "roles"))
def test_template_refuses_unsafe_configuration(change):
    config = yaml.safe_load((ROOT / "compose.pilot.yaml").read_text(encoding="utf8"))
    services = config["services"]
    if change == "published_db":
        services["db"]["ports"] = ["5432:5432"]
    if change == "login":
        services["web"]["environment"]["DD_WEB_ALLOW_ANONYMOUS"] = "1"
    if change == "migrator":
        services["api"]["environment"]["DD_DATABASE_URL"] = services["migrate"]["environment"]["DD_DATABASE_URL"]
    if change == "auto":
        services["collector"]["environment"]["DD_AUTO_MIGRATE"] = "1"
    if change == "dependency":
        services["api"]["depends_on"]["migrate"]["condition"] = "service_started"
    if change == "roles":
        services["db"]["volumes"] = []
    with pytest.raises(ValueError):
        tool.check_template(config)


def test_no_inherited_site_settings_or_passwords_in_command(tmp_path, monkeypatch):
    for key in ("DD_DATABASE_URL", "PILOT_DB_APP_PASSWORD", "PGHOSTADDR", "PGSERVICE", "PGDATABASE"):
        monkeypatch.setenv(key, "forbidden")
    drill = tool.Drill(tmp_path, tmp_path)

    def capture(command, *, env, **kwargs):
        assert "forbidden" not in str(env)
        assert env["PGHOST"] == "127.0.0.1" and env["PGUSER"] == tool.APP
        assert env["PGPASSWORD"] not in str(command)
        assert kwargs["check"] and kwargs["timeout"] > 0
        return subprocess.CompletedProcess(command, 0, stdout=b"ok\n")

    monkeypatch.setattr(subprocess, "run", capture)
    assert drill.sql("SELECT 1;", role=tool.APP) == "ok"


def test_restore_rejects_changed_snapshot_or_source_database(tmp_path, monkeypatch):
    drill = tool.Drill(tmp_path, tmp_path)
    monkeypatch.setattr(drill, "run", lambda *a, **k: pytest.fail("database must not be touched"))
    digest = hashlib.sha256(b"before").hexdigest()
    for db, payload in (("pilot", b"before"), ("pilot_rollback", b"after")):
        with pytest.raises(ValueError):
            archive = tmp_path / "snapshot"
            archive.write_bytes(payload)
            drill.restore(db, (archive, digest), "v1", [])


def test_same_row_count_with_different_payload_fails_verification(tmp_path, monkeypatch):
    drill = tool.Drill(tmp_path, tmp_path)
    calls = []
    monkeypatch.setattr(drill, "sql", lambda *a: None)
    monkeypatch.setattr(drill, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(drill, "inspect", lambda *a: [{"temp": 60}])
    archive = tmp_path / "snapshot"
    archive.write_bytes(b"snapshot")
    snapshot = archive, hashlib.sha256(b"snapshot").hexdigest()
    with pytest.raises(ValueError):
        drill.restore("pilot_recovered", snapshot, "v2", [{"temp": 61}])
    assert "--single-transaction" in calls[0] and "--exit-on-error" in calls[0]


def test_failing_stage_is_reported_without_dsn_or_command_details(monkeypatch, tmp_path, capsys):
    def fail(pg_bin, report):
        report["stage"] = "rollback"
        raise subprocess.CalledProcessError(1, "private-command", stderr=b"private-url")

    monkeypatch.setattr(tool, "rehearse", fail)
    assert tool.main(["--pg-bin", str(tmp_path)]) == 1
    out, err = capsys.readouterr()
    assert not err and "private" not in out
    report = json.loads(out)
    assert report["ok"] is False and report["stage"] == "rollback"

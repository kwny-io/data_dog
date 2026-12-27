"""Offline contract checks. No driver, application configuration or database is required."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

_TEST_URL = "postgresql+psycopg://demo:mock-password@private.invalid/site?application_name=mock-key"


@pytest.fixture
def capacity(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "tools" / "fleet_capacity.py"
    spec = importlib.util.spec_from_file_location("fleet_capacity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("DD_CAPACITY_PG_URL", raising=False)
    monkeypatch.setenv("DD_DATABASE_URL", _TEST_URL)
    # Even a regression that tries to connect must not contact a database.
    monkeypatch.setitem(sys.modules, "psycopg", None)
    return module


def invoke_json(capacity, capsys, *args, code=0):
    assert capacity.main([*args, "--json"]) == code
    out, err = capsys.readouterr()
    assert not err
    for secret in ("postgresql://", "mock-password", "private.invalid", "mock-key"):
        assert secret not in out
    return json.loads(out)


def test_go2_defaults_do_not_connect(capacity, capsys, monkeypatch):
    monkeypatch.setenv("DD_CAPACITY_PG_URL", _TEST_URL)
    forbidden = Mock(side_effect=AssertionError("unexpected database probe"))
    monkeypatch.setattr(capacity, "_postgres_sizes", forbidden)
    report = invoke_json(capacity, capsys)
    assert report["telemetry"] == {
        "events_per_second": 60,
        "events_per_day": 5_184_000,
        "retained_events": 155_520_000,
        "daily_logical_bytes": None,
        "retained_logical_bytes": None,
        "retained_disk_bytes_estimate": None,
    }
    assert report["offline"] == {
        "events": 36_000,
        "quota_floor_bytes": 9_216_000,
        "serialized_bytes": None,
        "quota_bytes_estimate": None,
    }
    assert report["postgres"]["status"] == "not_requested"
    forbidden.assert_not_called()


def test_distinct_storage_costs_and_offline_window(capacity, capsys):
    report = invoke_json(
        capacity,
        capsys,
        "--devices",
        "3",
        "--joints",
        "4",
        "--hz",
        "2.5",
        "--online-hours",
        "1.5",
        "--retention-days",
        "7",
        "--row-bytes",
        "512",
        "--disk-row-bytes",
        "1500",
        "--offline-minutes",
        "12.5",
        "--spool-event-bytes",
        "800",
    )
    t = report["telemetry"]
    assert t["events_per_second"] == 30
    assert t["events_per_day"] == 162_000
    assert t["daily_logical_bytes"] == 162_000 * 512
    assert t["retained_logical_bytes"] == 162_000 * 7 * 512
    assert t["retained_disk_bytes_estimate"] == 162_000 * 7 * 1500
    assert report["offline"]["events"] == 22_500
    assert report["offline"]["serialized_bytes"] == 22_500 * 800
    assert report["offline"]["quota_bytes_estimate"] == 22_500 * 800


def test_whole_frames_and_minimum_charge(capacity, capsys):
    report = invoke_json(
        capacity,
        capsys,
        "--hz",
        "0.1",
        "--online-hours",
        "0.001",
        "--offline-minutes",
        "0.2",
        "--spool-event-bytes",
        "100",
    )
    assert report["telemetry"]["events_per_day"] == 12  # ceil(0.36) frames
    assert report["offline"]["events"] == 24  # ceil(1.2) frames
    assert report["offline"]["serialized_bytes"] == 24 * 100
    assert report["offline"]["quota_bytes_estimate"] == 24 * 256


def test_large_decimal_inputs_round_up_only_after_multiplication(capacity, capsys):
    report = invoke_json(
        capacity,
        capsys,
        "--joints",
        "1",
        "--hz",
        "999999999.999999",
        "--offline-minutes",
        "999999999.999999",
    )
    # (10^9 - 10^-6)^2 * 60 has a small positive fraction even at this scale.
    assert report["offline"]["events"] == 60 * (10**18 - 2000) + 1


def test_no_outage_and_no_disk_measurement(capacity, capsys):
    report = invoke_json(capacity, capsys, "--offline-minutes", "0", "--row-bytes", "40")
    assert set(report["offline"].values()) == {0}
    assert report["telemetry"]["retained_disk_bytes_estimate"] is None


@pytest.mark.parametrize(
    "args",
    [
        ["--devices", "0"],
        ["--devices", "1.5"],
        ["--joints", "-2"],
        ["--hz", "NaN"],
        ["--hz", "inf"],
        ["--hz", "0"],
        ["--hz", "1e999999"],
        ["--online-hours", "24.000001"],
        ["--online-hours", "0"],
        ["--retention-days", "-1"],
        ["--row-bytes", "0"],
        ["--disk-row-bytes", "abc"],
        ["--offline-minutes", "-1"],
        ["--spool-event-bytes", "262145"],
        ["--pg-url", _TEST_URL],
        ["--devices", _TEST_URL],
        ["--retention-days"],
    ],
)
def test_invalid_arguments_return_safe_json_before_probe(capacity, capsys, monkeypatch, args):
    probe = Mock()
    monkeypatch.setattr(capacity, "_postgres_sizes", probe)
    result = invoke_json(capacity, capsys, "--postgres", *args, code=2)
    assert result["error"]
    probe.assert_not_called()


def test_chinese_console_and_error_output(capacity, capsys):
    assert capacity.main([]) == 0
    out = capsys.readouterr().out
    assert "5,184,000" in out and "逻辑量" in out and "未知" in out
    assert "未连接 PostgreSQL" in out
    assert capacity.main(["--url", _TEST_URL]) == 2
    out, err = capsys.readouterr()
    assert not out and "参数错误" in err and "mock-password" not in err


@pytest.fixture
def db(capacity, monkeypatch):
    connection = Mock()
    driver = SimpleNamespace(connect=Mock(return_value=connection))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setenv("DD_CAPACITY_PG_URL", _TEST_URL)
    return driver, connection


@pytest.mark.parametrize(
    ("rows", "stored", "data", "indexes"),
    [
        ([("r", 1200, 300)], 1, 1200, 300),
        ([("p", None, None), ("p", None, None), ("r", 512, 90), ("r", 128, 8)], 2, 640, 98),
        ([("p", None, None)], 0, 0, 0),
    ],
)
def test_read_only_relation_sizes(capacity, capsys, db, rows, stored, data, indexes):
    driver, conn = db

    def query(sql):
        assert conn.read_only is True
        assert sql.strip().startswith("WITH RECURSIVE")
        assert "pg_catalog.pg_inherits" in sql and "UNION ALL" not in sql
        assert "pg_catalog.pg_table_size" in sql and "pg_catalog.pg_indexes_size" in sql
        assert "to_regclass('public.telemetry_events')" in sql
        assert "FROM public.telemetry_events" not in sql
        return SimpleNamespace(fetchall=lambda: rows)

    conn.execute.side_effect = query
    report = invoke_json(capacity, capsys, "--postgres")
    assert report["postgres"] == {
        "status": "measured",
        "storage_tables": stored,
        "table_bytes": data,
        "index_bytes": indexes,
        "total_bytes": data + indexes,
    }
    assert report["telemetry"]["retained_disk_bytes_estimate"] is None
    args, options = driver.connect.call_args
    assert args == (_TEST_URL.replace("+psycopg", ""),)
    assert "default_transaction_read_only=on" in options["options"]
    assert "statement_timeout=" in options["options"] and options["connect_timeout"] > 0
    conn.execute.assert_called_once()
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
    conn.close.assert_called_once()


@pytest.mark.parametrize("rows", [[], [("r", None, 20)], [("r", 10, 3), ("f", None, None)]])
def test_no_partial_physical_result(capacity, capsys, db, rows):
    _, conn = db
    conn.execute.return_value.fetchall.return_value = rows
    report = invoke_json(capacity, capsys, "--postgres", code=1)
    assert report["postgres"]["status"] == "unavailable"
    assert "total_bytes" not in report["postgres"]


@pytest.mark.parametrize(
    "url", ["", "sqlite:///local.db", "postgresql://[broken", "postgresql:///"]
)
def test_pg_requires_dedicated_postgres_url(capacity, capsys, db, monkeypatch, url):
    driver, _ = db
    monkeypatch.setenv("DD_CAPACITY_PG_URL", url)
    report = invoke_json(capacity, capsys, "--postgres", code=1)
    assert report["postgres"]["status"] == "unavailable"
    driver.connect.assert_not_called()


def test_measured_size_separate_from_forecast(capacity, capsys, db):
    _, conn = db
    conn.execute.return_value.fetchall.return_value = [("r", 1024, 512)]
    assert capacity.main(["--postgres"]) == 0
    out, err = capsys.readouterr()
    assert not err and "留存表和索引物理量估算  未知" in out
    assert "表  1,024 B" in out and "索引  512 B" in out and "合计  1,536 B" in out
    assert "private.invalid" not in out and "mock-password" not in out


def test_optional_driver_missing(capacity, capsys, monkeypatch):
    monkeypatch.setenv("DD_CAPACITY_PG_URL", _TEST_URL)
    report = invoke_json(capacity, capsys, "--postgres", code=1)
    assert "驱动" in report["postgres"]["error"]


def test_database_failures_keep_estimate_and_hide_credentials(capacity, capsys, db):
    driver, conn = db
    conn.execute.side_effect = RuntimeError(_TEST_URL)
    report = invoke_json(capacity, capsys, "--postgres", code=1)
    assert report["telemetry"]["events_per_day"] == 5_184_000
    assert report["postgres"]["status"] == "unavailable"
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()
    driver.connect.side_effect = OSError(_TEST_URL)
    assert capacity.main(["--postgres"]) == 1
    out, err = capsys.readouterr()
    assert not err and "实测未知" in out
    assert "private.invalid" not in out and "mock-password" not in out

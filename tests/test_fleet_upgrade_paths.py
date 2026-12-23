"""Both the November local database and the December fleet database must upgrade."""
import sqlite3

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from alembic import command
from data_dog.storage import repository
from data_dog.storage.migrations import current_revision, make_config


@pytest.mark.parametrize("origin", ["c4d5e6f7a8b9", "e250db65ae94"])
def test_join_fleet_and_trace_preserves_data(tmp_path, origin):
    path = tmp_path / "existing.db"
    url = "sqlite:///" + path.as_posix()
    config = make_config(url)
    command.upgrade(config, origin)
    engine = create_engine(url)
    first = {"candidate_id": "before", "device_sn": "fleet.simulation.A",
             "component_ref": "joint_motor.front_left_hip", "signal": "temperature",
             "window_start": "2026-12-01T01:00:00Z", "window_end": "2026-12-01T01:00:01Z"}
    with Session(engine) as s, s.begin():
        # Insert a real row using only the columns available on this branch.
        from sqlalchemy import MetaData, Table
        table = Table("candidates", MetaData(), autoload_with=engine)
        fields = dict(first, tenant_id="demo", severity_hint="info", sample_count=1,
                      rule_matches=[], anomaly_score=0.0, evidence=[], evidence_refs=[],
                      detector_provenance="legacy", created_at=123.0)
        if "updated_at" in table.c:
            fields["updated_at"] = 456.0
        s.execute(table.insert().values(**fields))
    engine.dispose()
    command.upgrade(config, "head")
    assert current_revision(url) == ScriptDirectory.from_config(config).get_current_head()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT created_at, updated_at FROM candidates").fetchone() == (
            123, 456 if origin == "c4d5e6f7a8b9" else 123)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"fleet_labels", "fleet_devices", "fleet_minutes", "part_cycles"} <= tables
        assert "fleet_schedules" in tables
        assert [r[2] for r in db.execute("PRAGMA index_info(ix_fleet_minutes_expiry)")] == [
            "tenant_id", "minute", "device_id"]
        columns = {r[1] for r in db.execute("PRAGMA table_info(investigation_run_log)")}
        assert {"trace_id", "request_id"} <= columns
        index_name = "ix_telemetry_component_cursor"
        assert [r[2] for r in db.execute(f"PRAGMA index_info({index_name})")] == [
            "tenant_id", "device_sn", "component_ref", "occurred_at", "event_id", "created_day"]
        plan = db.execute(
            "EXPLAIN QUERY PLAN SELECT metrics FROM telemetry_events "
            "WHERE tenant_id=? AND device_sn=? AND component_ref=? AND occurred_at<? "
            "ORDER BY occurred_at DESC, event_id DESC, created_day DESC LIMIT 100",
            ("demo", "fleet.simulation.A", "joint_motor.front_left_hip", "2026-12-31"),
        ).fetchall()
        assert any(index_name in row[-1] for row in plan)
        assert not any("TEMP B-TREE" in row[-1] for row in plan)
    with Session(engine) as s, s.begin():
        repository.save_candidates(s, [{**first, "candidate_id": "after"}], tenant_id="demo")
        assert repository.get_candidate(s, "after", tenant_id="demo")["updated_at"] > 0
    engine.dispose()

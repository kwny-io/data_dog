"""Fleet write batching. Real PostgreSQL tests are restricted to pg_temp."""
import os
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from data_dog.data_plane.events import NormalizedTelemetryEvent
from data_dog.storage import repository as repo
from data_dog.storage.models import TelemetryEventRow


def _sample(i, temperature=42):
    return NormalizedTelemetryEvent(
        event_id=f"e{i}", tenant_id="spoof", device_sn="sim",
        occurred_at="2026-01-01T00:00:00Z", component_type="motor",
        component_instance=f"axis{i % 12}", metrics={"temperature": temperature},
        status_codes=["ok"],
    )


def test_postgres_batch_preserves_individual_day_buckets_and_propagates_errors(monkeypatch):
    session = Mock(spec=Session)
    session.get_bind.return_value.dialect = postgresql.dialect()
    clock = iter([86399.5, 86400.0])
    monkeypatch.setattr(repo.M, "_now", lambda: next(clock))
    session.execute.side_effect = IntegrityError("write", {}, ValueError("bad row"))
    with pytest.raises(IntegrityError):
        repo.save_fleet_telemetry(session, [_sample(1), _sample(2)], tenant_id="north")
    session.execute.assert_called_once()
    stmt, rows = session.execute.call_args.args
    assert stmt is repo._upsert_stmt(TelemetryEventRow, "postgresql")
    assert [(r["created_at"], r["created_day"]) for r in rows] == [(86399.5, 0), (86400.0, 1)]
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


def test_unsupported_dialect_still_uses_row_fallback(monkeypatch):
    session = Mock(spec=Session)
    session.get_bind.return_value.dialect.name = "other"
    fallback = Mock(return_value=2)
    monkeypatch.setattr(repo, "save_telemetry", fallback)
    samples = [_sample(1), _sample(2)]
    assert repo.save_fleet_telemetry(session, samples, tenant_id="north") == 2
    fallback.assert_called_once_with(session, samples, tenant_id="north")


@pytest.mark.parametrize("dialect", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)])
def test_fleet_batch_execution_replay_and_rollback(dialect, monkeypatch):
    url = "sqlite://" if dialect == "sqlite" else os.getenv("DD_TEST_PG_URL")
    if not url:
        pytest.skip("requires isolated PostgreSQL")
    engine = create_engine(url)
    inserts = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT"):
            inserts.append((executemany, len(parameters)))

    try:
        with engine.connect() as conn:
            assert conn.dialect.name == dialect
            if dialect == "postgresql":
                conn.execution_options(schema_translate_map={None: "pg_temp"})
            TelemetryEventRow.__table__.create(conn)
            event.listen(conn, "before_cursor_execute", capture)
            with Session(conn, join_transaction_mode="create_savepoint") as session:
                monkeypatch.setattr(repo.M, "_now", lambda: 100.0)
                batch = [_sample(i) for i in range(60)]
                assert repo.save_fleet_telemetry(session, batch, tenant_id="north") == 60
                assert inserts == [(True, 60)]
                monkeypatch.setattr(repo.M, "_now", lambda: 200.0)
                changed = [_sample(i, 80) for i in range(60)]
                repo.save_fleet_telemetry(session, changed, tenant_id="north")
                repo.save_fleet_telemetry(session, batch, tenant_id="south")
                assert session.query(TelemetryEventRow).count() == 120
                row = session.get(TelemetryEventRow, ("north", "e0", 0))
                assert row.created_at == 100.0 and row.metrics == {"temperature": 80}
                assert row.component_ref == "motor.axis0" and row.status_codes == ["ok"]
                assert session.get(TelemetryEventRow, ("south", "e0", 0)).metrics == {"temperature": 42}
                session.rollback()
                assert session.query(TelemetryEventRow).count() == 0
    finally:
        engine.dispose()

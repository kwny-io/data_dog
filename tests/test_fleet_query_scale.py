"""Opt-in PostgreSQL load check. All DDL and generated data live in pg_temp."""
import os
from contextlib import contextmanager

import pytest
from sqlalchemy import MetaData, create_engine, text
from sqlalchemy.orm import Session

from data_dog import fleet_retention
from data_dog.storage.models import AuditLogRow, FleetDevice, FleetMinute, TelemetryEventRow


@pytest.mark.skipif(not os.getenv("DD_TEST_PG_URL"), reason="requires isolated PostgreSQL")
def test_batched_retention_on_postgres(monkeypatch):
    engine = create_engine(os.environ["DD_TEST_PG_URL"])
    try:
        with engine.connect() as conn:
            assert conn.dialect.name == "postgresql"
            conn.execution_options(schema_translate_map={None: "pg_temp"})
            for model in (FleetDevice, FleetMinute, AuditLogRow):
                model.__table__.create(conn)

            @contextmanager
            def scope(*, tenant_id):
                assert tenant_id == "test"
                with Session(conn, join_transaction_mode="create_savepoint") as s, s.begin():
                    yield s

            with scope(tenant_id="test") as s:
                for src in ("simulation", "live"):
                    s.add(FleetDevice(tenant_id="test", device_id=src, source=src,
                                      serial="A", channel="file"))
                    for i in range(5):
                        s.add(FleetMinute(tenant_id="test", device_id=src, minute=i * 60,
                                          samples=1, crossings=0))
            monkeypatch.setattr(fleet_retention, "session_scope", scope)
            policy = fleet_retention.Policy(source="simulation", keep_days=30, batch_size=2)
            report = fleet_retention.run("test", policy, max_batches=2, apply=True)
            assert report["deleted"] == 4
            with scope(tenant_id="test") as s:
                assert s.query(FleetMinute).filter_by(device_id="simulation").one().minute == 240
                assert s.query(FleetMinute).filter_by(device_id="live").count() == 5
                assert s.query(AuditLogRow).count() == 2
    finally:
        engine.dispose()


@pytest.mark.skipif(not os.getenv("DD_TEST_PG_URL") or not os.getenv("DD_FLEET_BENCH_ROWS"),
                    reason="requires isolated PostgreSQL and DD_FLEET_BENCH_ROWS")
def test_component_page_on_generated_history():
    size = int(os.environ["DD_FLEET_BENCH_ROWS"])
    assert 100_000 <= size <= 5_000_000
    engine = create_engine(os.environ["DD_TEST_PG_URL"])
    try:
        with engine.connect() as conn:
            assert conn.dialect.name == "postgresql"
            table = TelemetryEventRow.__table__.to_metadata(MetaData(), schema="pg_temp")
            table.create(conn)
            conn.execute(text("""
                INSERT INTO pg_temp.telemetry_events
                (tenant_id,event_id,created_day,device_sn,occurred_at,component_ref,
                 metrics,status_codes,operating_condition,operator_id,operator_version,
                 binding_revision,raw_log_ref,created_at)
                SELECT 'bench', n::text, n/86400, 'fleet.simulation.' || (n/12)%20,
                       to_char(timestamp '2026-01-01' + n * interval '1 second',
                               'YYYY-MM-DD"T"HH24:MI:SS"Z"'), 'axis-' || n%12,
                       '{"temperature": 50}', '[]','walk','','','','',n
                FROM generate_series(0, :last) AS n
            """), {"last": size - 1})
            conn.exec_driver_sql("ANALYZE pg_temp.telemetry_events")
            query = """
                SELECT metrics, event_id FROM pg_temp.telemetry_events
                WHERE tenant_id='bench' AND device_sn='fleet.simulation.0'
                    AND component_ref='axis-0' AND occurred_at < '2027-01-01'
                ORDER BY occurred_at DESC, event_id DESC, created_day DESC LIMIT 100
            """
            plan = conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query).scalar()[0]
            print(f"rows={size} page=100 query_ms={plan['Execution Time']}")
            assert "ix_telemetry_component_cursor" in str(plan)
            assert "'Node Type': 'Sort'" not in str(plan)
            last = (size - 1) // 240 * 240
            assert [int(r.event_id) for r in conn.exec_driver_sql(query)] == [
                last - 240 * i for i in range(100)]
            # Connection close rolls back all test objects, including indexes.
    finally:
        engine.dispose()

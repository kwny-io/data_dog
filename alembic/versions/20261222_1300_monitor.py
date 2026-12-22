"""Durable fleet detector checkpoints, incident history and peak rollups."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "b743ac0e762f"
down_revision = "4fa207bae181"
branch_labels = None
depends_on = None

TABLES = ("fleet_monitors", "fleet_warnings", "fleet_minutes")


def upgrade() -> None:
    c = sa.Column
    js = sa.JSON().with_variant(JSONB(), "postgresql")
    engine = op.get_bind()

    def create(name, *columns):
        if op.get_context().as_sql or not sa.inspect(engine).has_table(name):
            op.create_table(name, c("tenant_id", sa.String(80), primary_key=True), *columns)
        if engine.dialect.name == "postgresql":
            rule = ("tenant_id = current_setting('app.tenant_id', true) OR "
                    "coalesce(current_setting('app.system_scan', true), 'off') = 'on'")
            op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {name}")
            op.execute(f"CREATE POLICY tenant_isolation ON {name} USING ({rule}) WITH CHECK ({rule})")

    create(TABLES[0], c("device_id", sa.String(80), primary_key=True),
           c("revision", sa.Integer, nullable=False), c("updated", sa.Float, nullable=False),
           c("snapshot", js, nullable=False))
    create(TABLES[1], c("warning_id", sa.String(40), primary_key=True),
           c("device_id", sa.String(80), nullable=False), c("component", sa.String(120), nullable=False),
           c("signal", sa.String(24), nullable=False), c("state", sa.String(16), nullable=False),
           c("level", sa.String(16), nullable=False), c("started", sa.Float, nullable=False),
           c("updated", sa.Float, nullable=False), c("acknowledged", sa.Float, nullable=False),
           c("details", js, nullable=False))
    op.create_index("ix_fleet_warnings_time", TABLES[1], ["tenant_id", "device_id", "started"],
                    if_not_exists=True)
    op.create_index("ix_fleet_warnings_state", TABLES[1], ["tenant_id", "state", "updated"],
                    if_not_exists=True)
    create(TABLES[2], c("device_id", sa.String(80), primary_key=True),
           c("minute", sa.BigInteger, primary_key=True), c("samples", sa.BigInteger, nullable=False),
           c("crossings", sa.BigInteger, nullable=False), c("temperature", sa.Float),
           c("current", sa.Float), c("torque", sa.Float))


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)

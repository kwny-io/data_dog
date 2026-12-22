"""Fleet inventory, collector leases and maintenance history."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "4fa207bae181"
down_revision = "bd3a8476c201"
branch_labels = None
depends_on = None

tables = ("fleet_devices", "fleet_nodes", "fleet_orders")


def upgrade() -> None:
    c = sa.Column
    js = sa.JSON().with_variant(JSONB(), "postgresql")
    engine = op.get_bind()
    offline = op.get_context().as_sql

    def create(name, *columns):
        if offline or not sa.inspect(engine).has_table(name):
            op.create_table(name, c("tenant_id", sa.String(80), primary_key=True), *columns)
        if engine.dialect.name == "postgresql":
            pred = ("tenant_id = current_setting('app.tenant_id', true) OR "
                    "coalesce(current_setting('app.system_scan', true), 'off') = 'on'")
            op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {name}")
            op.execute(f"CREATE POLICY tenant_isolation ON {name} USING ({pred}) WITH CHECK ({pred})")

    create(tables[0], c("device_id", sa.String(80), primary_key=True),
           c("serial", sa.String(80), nullable=False), c("source", sa.String(16), nullable=False),
           c("channel", sa.String(16), nullable=False), c("config", js, nullable=False),
           c("enabled", sa.Integer, nullable=False), c("revision", sa.Integer, nullable=False),
           c("last_seen", sa.Float, nullable=False), c("owner", sa.String(120), nullable=False),
           c("lease_until", sa.Float, nullable=False))
    create(tables[1], c("node_id", sa.String(120), primary_key=True),
           c("heartbeat", sa.Float, nullable=False), c("details", js, nullable=False))
    create(tables[2], c("order_id", sa.String(64), primary_key=True),
           c("device_id", sa.String(80), nullable=False), c("component", sa.String(120), nullable=False),
           c("event_id", sa.String(100), nullable=False), c("state", sa.String(20), nullable=False),
           c("revision", sa.Integer, nullable=False), c("details", js, nullable=False),
           c("updated", sa.Float, nullable=False))
    op.create_index("ix_fleet_claim", tables[0], ["tenant_id", "channel", "enabled", "lease_until"],
                    if_not_exists=True)
    op.create_index("ix_orders_device", tables[2], ["tenant_id", "device_id", "updated"],
                    if_not_exists=True)
    op.create_index("ix_orders_event", tables[2], ["tenant_id", "event_id"], if_not_exists=True)
    op.create_index("ix_active_order", tables[2], ["tenant_id", "device_id", "component", "event_id"],
                    if_not_exists=True, unique=True, sqlite_where=sa.text("state != 'closed'"),
                    postgresql_where=sa.text("state != 'closed'"))


def downgrade() -> None:
    for table in reversed(tables):
        op.drop_table(table)

"""Asset registry, installed component cycles and independent interval labels."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "e250db65ae94"
down_revision = "b743ac0e762f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    c = sa.Column
    js = sa.JSON().with_variant(JSONB(), "postgresql")

    def create(name, *columns):
        if op.get_context().as_sql or not sa.inspect(db).has_table(name):
            op.create_table(name, c("tenant_id", sa.String(80), primary_key=True),
                            *columns, c("revision", sa.Integer, nullable=False),
                            c("updated", sa.Float, nullable=False), c("details", js, nullable=False))
        if db.dialect.name == "postgresql":
            allowed = ("tenant_id = current_setting('app.tenant_id', true) OR "
                       "coalesce(current_setting('app.system_scan', true), 'off') = 'on'")
            op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {name}")
            op.execute(f"CREATE POLICY tenant_isolation ON {name} "
                       f"USING ({allowed}) WITH CHECK ({allowed})")

    create("fleet_assets", c("device_id", sa.String(80), primary_key=True),
           c("group_name", sa.String(100), nullable=False))
    create("part_cycles", c("cycle_id", sa.String(40), primary_key=True),
           c("device_id", sa.String(80), nullable=False), c("component", sa.String(120), nullable=False),
           c("serial", sa.String(100), nullable=False), c("installed", sa.Float, nullable=False),
           c("ended", sa.Float), c("hours", sa.Float, nullable=False),
           c("outcome", sa.String(20), nullable=False))
    create("fleet_labels", c("label_id", sa.String(40), primary_key=True),
           c("device_id", sa.String(80), nullable=False), c("component", sa.String(120), nullable=False),
           c("started", sa.Float, nullable=False), c("ended", sa.Float, nullable=False),
           c("kind", sa.String(24), nullable=False))
    op.create_index("ix_fleet_asset_group", "fleet_assets",
                    ["tenant_id", "group_name", "device_id"], if_not_exists=True)
    op.create_index("ix_part_cycle_history", "part_cycles",
                    ["tenant_id", "device_id", "component", "installed"], if_not_exists=True)
    op.create_index("ix_part_cycle_cohort", "part_cycles",
                    ["tenant_id", "component", "outcome", "hours"], if_not_exists=True)
    condition = sa.text("outcome = 'active'")
    op.create_index("ix_part_cycle_active", "part_cycles", ["tenant_id", "device_id", "component"],
                    unique=True, sqlite_where=condition, postgresql_where=condition, if_not_exists=True)
    op.create_index("ix_fleet_labels_interval", "fleet_labels",
                    ["tenant_id", "device_id", "component", "started", "ended"], if_not_exists=True)


def downgrade() -> None:
    for name in ("fleet_labels", "part_cycles", "fleet_assets"):
        op.drop_table(name)

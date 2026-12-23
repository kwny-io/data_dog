"""Tenant-scoped periodic maintenance and linked work orders."""
import sqlalchemy as sa

from alembic import op

revision = "b701dca39e8f"
down_revision = "cd34bb579ae2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    if op.get_context().as_sql or not sa.inspect(db).has_table("fleet_schedules"):
        op.create_table(
            "fleet_schedules",
            sa.Column("tenant_id", sa.String(80), primary_key=True),
            sa.Column("device_id", sa.String(80), primary_key=True),
            sa.Column("component", sa.String(120), primary_key=True),
            sa.Column("due", sa.Float, nullable=False),
            sa.Column("interval_days", sa.Integer, nullable=False),
            sa.Column("lead_days", sa.Integer, nullable=False),
            sa.Column("enabled", sa.Integer, nullable=False),
            sa.Column("revision", sa.Integer, nullable=False),
            sa.Column("order_id", sa.String(40), nullable=False),
        )
    if db.dialect.name == "postgresql":
        allowed = ("tenant_id = current_setting('app.tenant_id', true) OR "
                   "coalesce(current_setting('app.system_scan', true), 'off') = 'on'")
        op.execute("ALTER TABLE fleet_schedules ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE fleet_schedules FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON fleet_schedules")
        op.execute("CREATE POLICY tenant_isolation ON fleet_schedules "
                   f"USING ({allowed}) WITH CHECK ({allowed})")


def downgrade() -> None:
    op.drop_table("fleet_schedules")

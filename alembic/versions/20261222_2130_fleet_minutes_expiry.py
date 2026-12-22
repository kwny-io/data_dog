"""Support tenant-scoped, oldest-first retention of fleet minute rollups."""
from alembic import op

revision = "cd34bb579ae2"
down_revision = "af80c2731be4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_fleet_minutes_expiry", "fleet_minutes",
                    ["tenant_id", "minute", "device_id"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_fleet_minutes_expiry", table_name="fleet_minutes", if_exists=True)

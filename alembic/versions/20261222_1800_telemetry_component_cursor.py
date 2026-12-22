"""Support component-specific telemetry history, label lookups and cursor pagination."""
from alembic import op

revision = "af80c2731be4"
down_revision = "d7a9e2f418bc"
branch_labels = None
depends_on = None

_NAME = "ix_telemetry_component_cursor"


def upgrade() -> None:
    op.create_index(_NAME, "telemetry_events",
                    ["tenant_id", "device_sn", "component_ref", "occurred_at", "event_id", "created_day"],
                    if_not_exists=True)


def downgrade() -> None:
    op.drop_index(_NAME, table_name="telemetry_events", if_exists=True)

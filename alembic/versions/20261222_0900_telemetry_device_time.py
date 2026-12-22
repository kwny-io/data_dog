"""按租户、设备和采样时间定位调查证据。"""
from alembic import op

revision = "bd3a8476c201"
down_revision = "a9c1d2e3f4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_telemetry_device_time", "telemetry_events",
                    ["tenant_id", "device_sn", "occurred_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_telemetry_device_time", table_name="telemetry_events", if_exists=True)

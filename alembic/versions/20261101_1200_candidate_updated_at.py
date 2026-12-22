"""add candidates.updated_at（自动分诊与候选列表改用「最近被观测到」的时间）

背景
----
2026-11-01 实测：注入堵转 → 仿真重启过 → 候选并进了两小时前那一行，
`created_at` 冻结在旧时间 → 自动分诊的时间窗判定"历史候选、不查"，
候选列表也把它排到后面几页。用户看到的就是"注入故障了但调查台没检测到"。

根因是 `candidate_id = hash(设备|部件|信号#seq)` 而 `seq` 活在采集侧进程内存里：
进程一重启 seq 归零，同一部件的同类故障算出**同一个 id**，upsert 并进旧行。
幂等 upsert 本身是对的；缺的是"这一行**刚刚又犯了**"这个信息——`created_at`
按设计是首次写入时间，不能覆盖（保留策略靠它）。

本迁移只加列 + 索引，**不动数据**：
- `updated_at` 先以 `created_at` 回填（历史行没有"最近活跃"信息，用首次写入
  作下界是最诚实的近似——它不会让任何历史行凭空变成"新近"）。
- 之后每次 `save_candidates` 的 upsert 都会把它刷新（见 `repository._candidate_values`）。

可逆：downgrade 删索引与列。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'b8c9d0e1f2a3'
down_revision: str | None = 'a9c1d2e3f4b5'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_cand_tenant_updated"


def upgrade() -> None:
    # 滚动升级期间旧采集进程尚未写入 updated_at，保留兼容默认值。
    # 旧记录按 created_at 回填，新版写入器每次 upsert 都更新该列。
    op.add_column(
        "candidates",
        sa.Column("updated_at", sa.Float(), nullable=False,
                  server_default=sa.text("0")),
    )
    op.execute(
        "UPDATE candidates SET updated_at = created_at WHERE updated_at = 0"
    )
    op.create_index(_INDEX, "candidates",
                    ["tenant_id", "updated_at", "candidate_id"], unique=False)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="candidates")
    op.drop_column("candidates", "updated_at")

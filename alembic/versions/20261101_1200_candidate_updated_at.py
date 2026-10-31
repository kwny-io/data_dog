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
    # 一次到位：`NOT NULL + server_default` 才能加到**已有表**上（两者缺一，SQLite 与
    # PG 都会拒绝给存量行补一个无值的 NOT NULL 列）。server_default 只是加列的手段，
    # 随后立刻回填真实值并去掉它——留着它意味着"漏写 updated_at 的行会得到 0"，
    # 那种行在按 updated_at 排序时会永久沉底，正是这次要修的错觉。
    op.add_column(
        "candidates",
        sa.Column("updated_at", sa.Float(), nullable=False,
                  server_default=sa.text("0")),
    )
    op.execute(
        "UPDATE candidates SET updated_at = created_at WHERE updated_at = 0"
    )
    # SQLite 不支持 `ALTER COLUMN ... DROP DEFAULT` / `SET NOT NULL`（实测报
    # "near ALTER: syntax error"），所以这一步必须走 batch 模式：SQLite 上重建表，
    # PG 上仍是一条 ALTER。
    with op.batch_alter_table("candidates") as batch:
        batch.alter_column("updated_at", existing_type=sa.Float(),
                           nullable=False, server_default=None)
    op.create_index(_INDEX, "candidates",
                    ["tenant_id", "updated_at", "candidate_id"], unique=False)


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="candidates")
    op.drop_column("candidates", "updated_at")

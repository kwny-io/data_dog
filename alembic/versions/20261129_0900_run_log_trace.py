"""add trace_id/request_id to investigation_run_log（链路追踪回查）

背景
----
"发现问题后在日志里找出问题"只做完了一半：stdout 的结构化日志已经带 `trace_id` /
`request_id`（见 core/logging.JsonFormatter），但**运行日志表里没有**。于是现实里最长走
的那条排查路径断了——

    值班看到 500 / 用户报"那次调查不对" → 从容器日志里抓到 trace_id
    → 回来查"这次 trace 到底跑了哪次调查、哪几步、为什么失败" → **查不到**

本迁移补上这两列，让 `GET /v1/investigations/runs?trace_id=...` 能一步定位。

- `trace_id`：W3C trace-id（32 hex）。异步调查由**提交请求**接力而来（worker 另起线程，
  ContextVar 不会自己跟过去，见 core/tracing.adopt_trace），故提交与执行能被同一个 id 串起。
- `request_id`：提交它的那次 HTTP 请求 id。同步路径与 trace_id 同属一个请求；异步路径
  与执行侧的 request_id 不同（不同线程），都留才能两边都查得到。
- 均带索引：按 trace 回查是本迁移的**唯一目的**，不建索引等于没做。

可逆：DROP COLUMN。
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'c4d5e6f7a8b9'
down_revision: str | None = 'b8c9d0e1f2a3'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("investigation_run_log", schema=None) as batch_op:
        batch_op.add_column(sa.Column("trace_id", sa.String(length=64),
                                      nullable=False, server_default=""))
        batch_op.add_column(sa.Column("request_id", sa.String(length=64),
                                      nullable=False, server_default=""))
        batch_op.create_index(batch_op.f("ix_investigation_run_log_trace_id"),
                              ["trace_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("investigation_run_log", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_investigation_run_log_trace_id"))
        batch_op.drop_column("request_id")
        batch_op.drop_column("trace_id")

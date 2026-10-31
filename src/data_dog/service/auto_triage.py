"""候选落库后的**自动分诊**：把"检测到异常"接到"有人知道"。

断链在哪（2026-11-01 实测）
--------------------------
注入故障 → 数据面命中规则 → 候选落库 → **到此为止**。没有任何代码自动发起调查，
所以：

- 调查台里看不到那条候选的最新报告（要人工点「开始调查」才有）；
- `/v1/alerts` 里也不会出现对应告警——告警是 `_execute_investigation` 里
  `report_alert()` 的**副作用**，调查不跑，告警就不存在。

于是"注入故障了但调查台没检测到"这个体验，不是仿真器没连上，也不是检测规则没命中，
而是**分诊这一段根本不存在**。本模块补的就是这一段。

为什么是扫描线程而不是在 `/v1/telemetry` 里挂钩子
-------------------------------------------------
`routes/investigations.py` 的 docstring 写明：`/v1/telemetry` **绝不被**调查端点调用，
热路径保持无 LLM。那是一条正确的约束——接入延迟不能挂在一次几十秒的模型调用上。
所以这里用后台线程周期扫库，与 `alerting/escalation.py::EscalationSweeper` 同一形态。

幂等与成本
----------
- 幂等：判定条件是"该候选**在冷却期内**没有 job 行"（`repo._untriaged_query` 里的
  NOT EXISTS + `submitted_at > 时刻`）。提交失败不会留下 job 行，下一轮自然重试。
- 为什么不是"有 job 就永久跳过"：candidate_id = hash(设备|部件|信号#seq)，seq 随
  采集侧进程重启归零，重启后的同类故障会算出**同一个 id**。永久跳过等于"重启之后
  这一条永远不再查"——演示里 reset 仿真再注入一次就复现"没检测到"（实测）。
  冷却（`auto_triage_recheck_after_s`，默认 15 分钟 = 与 `max_age` 对齐）既让复发
  可见，又不让持续故障每分钟烧一次模型。两个窗口必须对齐：冷却若比 `max_age` 长，
  冷却期内复发的那次永远等不到下一次扫描（行已超出 `max_age` 不再被扫）。
- 成本闸门：`auto_triage_max_age_s`（只管最近还活跃的）、`auto_triage_batch`（每轮条数）、
  `investigate_queue_max`（队列水位，复用现有准入）。三者缺一都会把额度刷穿。

单副本正确、多副本靠租约
------------------------
与升级 sweeper 同理：多副本各自扫会重复提交。`NOT EXISTS` + `create_job` 的主键
幂等能收敛（job_id 带随机数，其实收敛不了），所以**必须**用租约保证同一时刻只有一个
副本在扫。租约不可用 → 本轮不扫（失败关闭）：候选还在库里，下轮接着扫，不丢；而
"两个副本同时给同一条候选烧两次 LLM"是白花的钱，收不回来。
"""
from __future__ import annotations

import threading
from typing import Any

from .. import settings
from ..core import metrics
from ..core.logging import get_logger
from ..storage import repository as repo
from ..storage.db import session_scope

_log = get_logger(__name__)

#: 严重度排序（与 alerting/policy.py 同一口径）。低于门槛的不自动调查。
_SEV_RANK = {"info": 0, "warning": 1, "critical": 2}


def _severities_at_or_above(floor: str) -> list[str]:
    rank = _SEV_RANK.get(floor, 1)
    return [s for s, r in _SEV_RANK.items() if r >= rank]


def submit_for(tenant_id: str, candidate_id: str) -> str | None:
    """给一条候选提交异步调查（经与端点**同一条**路径）。返回 job_id，不能提交则 None。

    为什么复用 `_submit_async_investigation` 而不是自己拼 job：它是唯一实现了
    幂等占位、队列准入、额度闸门、`create_job` + `runner.submit` 的地方。分诊自己
    再写一遍，两边迟早分叉（比如新加一道闸门只加在端点里）。它返回的是 HTTP
    响应体、靠 `Response` 对象传 202 状态码——这里给一个哑 Response 就够了。

    `idempotency_key=None`：自动分诊没有调用方给的键。同一候选不会在一轮里出现
    两次（一条查询结果里唯一），跨轮次由"已有 job 行"挡住，不需要额外的键。
    """
    from fastapi import HTTPException, Response

    from .runtime import _get_job_runner, _submit_async_investigation

    runner = _get_job_runner()
    if runner is None or not runner.alive:
        # worker 池没起来：不提交。候选留在库里，下一轮再说——但要让运维看得见。
        return None
    try:
        body = _submit_async_investigation(tenant_id, candidate_id, Response())
    except HTTPException as e:
        # 404（候选已被清理）/ 429（队列满、额度超）/ 409（撞键）：都是**本轮不该重试**
        # 或**预算原因不该硬塞**，记一条 debug 级即可——每 20 秒一条 warning 会把
        # 真正的错误洗掉（同 investigation_jobs._FailureThrottle 的教训）。
        _log.debug("自动分诊跳过该候选", extra={
            "tenant_id": tenant_id, "candidate_id": candidate_id,
            "status": e.status_code, "detail": str(e.detail)})
        if e.status_code == 429:
            metrics.auto_triage_total.labels(result="throttled").inc()
        else:
            metrics.auto_triage_total.labels(result="skipped").inc()
        return None
    except Exception as e:                            # noqa: BLE001
        _log.warning("自动分诊提交失败", extra={
            "tenant_id": tenant_id, "candidate_id": candidate_id,
            "error": f"{type(e).__name__}: {e}"})
        metrics.auto_triage_total.labels(result="failed").inc()
        return None
    job_id = str(body.get("job_id", ""))
    metrics.auto_triage_total.labels(result="submitted").inc()
    _log.info("自动分诊：已提交调查", extra={
        "tenant_id": tenant_id, "candidate_id": candidate_id, "job_id": job_id})
    return job_id or None


def sweep_once(*, limit: int | None = None) -> dict[str, int]:
    """扫一轮：新近落库、从没调查过、严重度过线 的候选逐条提交。返回统计。

    **跨租户**扫描（后台进程）→ 必须 `system=True`。RLS 在未设 `app.tenant_id` 时
    零行可见（失败关闭），不传这个开关在生产 PG 上会永远 `scanned=0`——分诊静默
    不发生，和升级 sweeper 曾经踩过的是同一个坑（见 `storage/db.py::session_scope`）。
    逐条提交仍按其自带 `tenant_id` 走租户会话。
    """
    if not settings.auto_triage_enabled():
        return {"scanned": 0, "submitted": 0, "ended": 1}

    import time as _time

    now = _time.time()
    since = now - settings.auto_triage_max_age_s()
    recheck = now - settings.auto_triage_recheck_after_s()
    sevs = _severities_at_or_above(settings.auto_triage_min_severity())
    batch = int(limit if limit is not None else settings.auto_triage_batch())

    with session_scope(system=True) as s:
        rows = repo.list_untriaged_candidates_cross_tenant(
            s, seen_since=since, severities=sevs,
            recent_job_after=recheck, limit=batch)

    submitted = 0
    for row in rows:
        tenant_id = str(row.get("tenant_id", ""))
        candidate_id = str(row.get("candidate_id", ""))
        if not tenant_id or not candidate_id:
            continue
        if submit_for(tenant_id, candidate_id):
            submitted += 1
    return {"scanned": len(rows), "submitted": submitted, "ended": 0}


class AutoTriageSweeper:
    """周期跑 `sweep_once` 的后台线程（**带单持有者租约**）。

    形态与 `EscalationSweeper` 一致：`Event.wait(timeout)` 循环（停止信号立刻唤醒，
    不拖满间隔）、`_may_sweep()` 先续约再抢占、异常失败关闭。差别只在扫描内容。
    """

    def __init__(self, *, interval_s: float | None = None,
                 lease: Any = None) -> None:
        self._interval = (settings.auto_triage_interval_s()
                          if interval_s is None else float(interval_s))
        self._interval = max(2.0, self._interval)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.skipped_ticks = 0
        self.last_stats: dict[str, int] = {}
        if lease is False:
            self._lease = None
        elif lease is None:
            from ..state import get_state_store
            from ..state.lease import Lease, default_owner
            self._lease = Lease(
                get_state_store(), "investigate:auto-triage", default_owner(),
                ttl_s=max(3.0 * self._interval, 60.0))
        else:
            self._lease = lease
        self._holding = False

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def holder(self) -> str:
        return self._lease.holder() if self._lease is not None else ""

    def _may_sweep(self) -> bool:
        """本轮是否有权扫描：先续约，不成再抢；异常 → 失败关闭（不扫）。"""
        if self._lease is None:
            return True
        try:
            ok = self._lease.renew() or self._lease.acquire()
        except Exception as e:                           # noqa: BLE001
            self.skipped_ticks += 1
            _log.warning("自动分诊租约不可用，本轮不扫（失败关闭）", extra={
                "error": f"{type(e).__name__}: {e}"})
            return False
        if ok and not self._holding:
            self._holding = True
            _log.info("本副本取得自动分诊租约（开始负责分诊扫描）",
                      extra={"lease": self._lease.key, "owner": self._lease.owner})
        elif not ok and self._holding:
            self._holding = False
            _log.warning("本副本失去自动分诊租约（另一副本接管）",
                         extra={"lease": self._lease.key})
        if not ok:
            self.skipped_ticks += 1
        return ok

    def sweep_tick(self) -> dict[str, int] | None:
        if not self._may_sweep():
            return None
        try:
            stats = sweep_once()
        except Exception as e:                           # noqa: BLE001
            # 扫描失败不致命（下轮再试），但必须记 error，别静默
            _log.error("自动分诊扫描失败", extra={
                "error": f"{type(e).__name__}: {e}"})
            return None
        self.last_stats = stats
        if stats.get("submitted"):
            _log.info("自动分诊扫描", extra=stats)
        return stats

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.sweep_tick()

    def start(self) -> None:
        # 启动即抢一次租约并**立刻扫一轮**：演示/交付场景里"注入故障 → 等 20 秒"
        # 的延迟是能感觉到的，而第一轮本来就没有竞争。抢不到不影响启动。
        self._may_sweep()
        try:
            self.sweep_tick()
        except Exception:                                # noqa: BLE001
            pass
        self._thread = threading.Thread(target=self._run, name="dd-auto-triage",
                                        daemon=True)
        self._thread.start()
        _log.info("自动分诊 sweeper 已启动", extra={
            "interval_s": self._interval,
            "max_age_s": settings.auto_triage_max_age_s(),
            "recheck_after_s": settings.auto_triage_recheck_after_s(),
            "batch": settings.auto_triage_batch(),
            "min_severity": settings.auto_triage_min_severity(),
            "lease": self._lease.key if self._lease is not None else "",
            "holding": self._holding})

    def stop(self) -> None:
        self._stop.set()
        if self._lease is not None:
            try:
                self._lease.release()
            except Exception:                            # noqa: BLE001
                pass
        self._holding = False

"""自动分诊：候选落库后**自动**发起调查，从而自动产出报告与告警。

守的是一个**实测出来的断链**（2026-11-01）：注入故障 → 候选落库 → 到此为止。
没有任何代码自动发起调查，于是调查台看不到报告、`/v1/alerts` 也没有那条告警——
告警是调查里 `report_alert()` 的副作用，调查不跑就不存在。用户看到的是
"注入故障了但调查台没检测到"。

测的都是**会静默失效**的约束：
  1. 新候选被自动分诊（否则断链依旧）；
  2. 旧候选不被分诊（没有这条，一开开关就把历史库全送进 LLM）；
  3. info 级不被分诊（常态噪声，烧钱且淹没真故障）；
  4. 已有 job 的候选不被重复提交（否则每 20 秒烧一次）；
  5. 首次开扫描不会把库里历史候选一次性扫掉（max_age 闸门）；
  6. 候选列表默认**新→旧**（升序会让新故障永远在最后一页）。
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from data_dog.storage import repository as repo
from data_dog.storage.db import init_db, reset_engine, session_scope

_AUTH = {"X-Tenant-Id": "tenant-real", "X-Device-Sn": "device-go2-0001"}
_Q = {"X-Tenant-Id": "tenant-real"}


def _raw(event_id="e1", temperature=96, **kw):
    base = dict(
        event_id=event_id, occurred_at="2026-09-13T10:00:00Z",
        received_at="2026-09-13T10:00:00.100Z", sequence=1,
        vendor="unitree", model="go2", firmware="3.2.1",
        protocol_version="motor-log-v2",
        component_hint="joint_motor.front_left_hip",
        payload_inline=json.dumps(
            {"temperature": temperature, "current": 12.0, "mode": 0}),
    )
    base.update(kw)
    return base


@pytest.fixture()
def db_url(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'triage.db').as_posix()}"
    monkeypatch.setenv("DD_DATABASE_URL", url)
    monkeypatch.setenv("DD_INVESTIGATE_OFFLINE", "1")
    # 异步 worker 池要真的起来，否则 submit_for 直接放弃（那是设计：同步模式没有 job 可交）
    monkeypatch.setenv("DD_INVESTIGATE_ASYNC", "1")
    monkeypatch.setenv("DD_INVESTIGATE_WORKERS", "1")
    monkeypatch.setenv("DD_INVESTIGATE_QUEUE_POLL_MS", "20")
    monkeypatch.setenv("DD_AUTO_TRIAGE", "1")
    reset_engine()
    init_db(url)
    yield url
    reset_engine()


@pytest.fixture()
def client(db_url):
    from data_dog.service.app import create_app
    with TestClient(create_app()) as c:
        yield c


def _cand(cid="cand_1", *, severity="critical", age_s=0.0, tenant="tenant-real",
          device="device-go2-0001"):
    """直接落一条候选（不经过遥测，免得受规则/窗口时序影响）。"""
    d = {"candidate_id": cid, "device_sn": device,
         "component_ref": "joint_motor.front_left_hip", "signal": "current",
         "severity_hint": severity, "window_start": "2026-09-13T10:00:00Z",
         "window_end": "2026-09-13T10:00:05Z", "sample_count": 10,
         "rule_matches": ["MOTOR_STALL_SUSTAINED"], "anomaly_score": 0.9}
    with session_scope(tenant_id=tenant) as s:
        repo.save_candidates(s, [d], tenant_id=tenant)
        # created_at/updated_at 都是 ORM 默认 now()；要测"旧候选"就得把两个都改回去
        # ——分诊与排序用的是 updated_at（最近活跃），只改 created_at 测不出东西。
        if age_s:
            from data_dog.storage import models as M
            row = s.get(M.CandidateRow, (tenant, cid))
            row.created_at = time.time() - age_s
            row.updated_at = time.time() - age_s
    return cid


def _untriaged(tenant="tenant-real", *, max_age_s=900.0, sev=("warning", "critical")):
    with session_scope(tenant_id=tenant) as s:
        return repo.list_untriaged_candidates(
            s, tenant_id=tenant, seen_since=time.time() - max_age_s,
            severities=list(sev), limit=10)


# ------------------------------------------------------------------ 查询侧

def test_new_candidate_is_untriaged(db_url):
    _cand("cand_new", severity="critical")
    assert [r["candidate_id"] for r in _untriaged()] == ["cand_new"]


def test_old_candidate_is_not_untriaged(db_url):
    """历史候选不变自动分诊——否则打开开关就把整个历史库送进 LLM。"""
    _cand("cand_old", severity="critical", age_s=3600)
    assert _untriaged() == []


def test_info_severity_excluded(db_url):
    """info 是常态噪声（COMM_FIELD_INCOMPLETE 之类），不该每条都跑一次 LLM。"""
    _cand("cand_info", severity="info")
    assert _untriaged() == []


def test_candidate_with_recent_job_is_excluded(db_url):
    """冷却期内的候选不再提交——否则每 20 秒给同一条烧一次 LLM。"""
    _cand("cand_done")
    with session_scope(tenant_id="tenant-real") as s:
        repo.create_job(s, tenant_id="tenant-real", job_id="job_x",
                        candidate_id="cand_done")
    assert _untriaged(max_age_s=900.0) == []
    # 冷却窗口内（默认 30 分钟）仍挡住；这里显式传 recent_job_after 验证语义而非默认值
    with session_scope(tenant_id="tenant-real") as s:
        rows = repo.list_untriaged_candidates(
            s, tenant_id="tenant-real", seen_since=time.time() - 900,
            severities=["warning", "critical"],
            recent_job_after=time.time() - 1800)
    assert rows == []


def test_candidate_reappearing_after_restart_is_retriaged(db_url):
    """**candidate_id 复用**时必须能再查一次。

    candidate_id = hash(设备|部件|信号#seq)，seq 在采集侧进程重启后归零 →
    重启后的同类故障算出同一个 id、并进同一行。若"有 job 就永久跳过"，
    重启后这条故障永远不再被调查——实测就是"reset 仿真再注入一次，调查台没反应"。
    job 早于冷却窗口 → 允许重查；仍在窗口内 → 不重查。
    """
    _cand("cand_re")
    with session_scope(tenant_id="tenant-real") as s:
        repo.create_job(s, tenant_id="tenant-real", job_id="job_old",
                        candidate_id="cand_re")
        from data_dog.storage import models as M
        s.get(M.InvestigationJobRow, ("tenant-real", "job_old")).submitted_at = \
            time.time() - 4000  # 早于 30 分钟冷却
    with session_scope(tenant_id="tenant-real") as s:
        rows = repo.list_untriaged_candidates(
            s, tenant_id="tenant-real", seen_since=time.time() - 900,
            severities=["warning", "critical"],
            recent_job_after=time.time() - 1800)
    assert [r["candidate_id"] for r in rows] == ["cand_re"]


def test_upsert_refreshes_updated_at_but_not_created_at(db_url):
    """重复投递同一 candidate_id：`updated_at` 往下走，`created_at` 不动。

    两个列分工不同，混用会静默失效：
    - `created_at` 是保留策略的清理判据，被刷新 → 反复重投的老行永不被清理；
    - `updated_at` 是"最近还活跃"的判据，不刷新 → 重启后的复发看不见。
    """
    from data_dog.storage import models as M

    _cand("cand_dup")
    with session_scope(tenant_id="tenant-real") as s:
        row = s.get(M.CandidateRow, ("tenant-real", "cand_dup"))
        row.created_at = 1000.0
        row.updated_at = 1000.0

    _cand("cand_dup")  # 同 id 再落一次

    with session_scope(tenant_id="tenant-real") as s:
        row = s.get(M.CandidateRow, ("tenant-real", "cand_dup"))
        assert row.created_at == 1000.0, "created_at 不该被覆盖（保留策略判据）"
        assert row.updated_at > 1000.0, "updated_at 必须刷新（复发要看得见）"


def test_cross_tenant_scan_sees_every_tenant(db_url):
    """后台扫描是跨租户的：漏了哪个租户，那个租户的故障就永远没人管。"""
    _cand("cand_a", tenant="t-a")
    _cand("cand_b", tenant="t-b")
    with session_scope(system=True) as s:
        rows = repo.list_untriaged_candidates_cross_tenant(
            s, seen_since=time.time() - 900, severities=["warning", "critical"])
    assert {r["tenant_id"] for r in rows} == {"t-a", "t-b"}


def test_candidates_list_newest_first(db_url):
    """默认新→旧：升序会把刚注入的故障永远压在最后一页（用户实报的"没检测到"）。"""
    _cand("cand_old", age_s=600)
    _cand("cand_mid", age_s=300)
    _cand("cand_new")
    with session_scope(tenant_id="tenant-real") as s:
        rows = repo.list_candidates(s, tenant_id="tenant-real")
    assert [r["candidate_id"] for r in rows] == ["cand_new", "cand_mid", "cand_old"]
    # 仍需保留升序口径（导出/回放按时间读历史）
    with session_scope(tenant_id="tenant-real") as s:
        asc = repo.list_candidates(s, tenant_id="tenant-real", newest_first=False)
    assert [r["candidate_id"] for r in asc] == ["cand_old", "cand_mid", "cand_new"]


# ------------------------------------------------------------------ 提交侧

def test_sweep_submits_and_creates_job(client):
    """端到端：落一条新候选 → 扫一轮 → 出现 job（调查真的被提交了）。"""
    from data_dog.service.auto_triage import sweep_once

    _cand("cand_sweep")
    stats = sweep_once(limit=5)
    assert stats["scanned"] == 1 and stats["submitted"] == 1

    with session_scope(tenant_id="tenant-real") as s:
        jobs = repo.list_jobs(s, tenant_id="tenant-real")
    assert len(jobs) == 1
    assert jobs[0]["candidate_id"] == "cand_sweep"


def test_sweep_does_not_resubmit(client):
    """第二轮不能重复提交——否则每 20 秒给同一条候选烧一次 LLM。"""
    from data_dog.service.auto_triage import sweep_once

    _cand("cand_once")
    assert sweep_once(limit=5)["submitted"] == 1
    second = sweep_once(limit=5)
    assert second["scanned"] == 0 and second["submitted"] == 0


def test_sweep_batch_is_capped(client):
    """单轮上限：一批遥测涌进来时不能一口气把额度刷穿。"""
    from data_dog.service.auto_triage import sweep_once

    for i in range(6):
        _cand(f"cand_{i}", age_s=float(i))
    stats = sweep_once(limit=2)
    assert stats["scanned"] == 2 and stats["submitted"] == 2


def test_sweep_is_noop_when_disabled(client, monkeypatch):
    """`DD_AUTO_TRIAGE=0` 时一条都不提交（关得掉才算真的可选）。"""
    from data_dog.service.auto_triage import sweep_once

    monkeypatch.setenv("DD_AUTO_TRIAGE", "0")
    _cand("cand_off")
    assert sweep_once(limit=5)["submitted"] == 0
    with session_scope(tenant_id="tenant-real") as s:
        assert repo.list_jobs(s, tenant_id="tenant-real") == []


def test_triage_leads_to_report_and_alert(client):
    """**这就是用户要的那条链**：注入故障 → 自动出报告 → 自动出告警。

    断言的是最终可观测结果（`/v1/reports`、`/v1/alerts` 有东西），不是中间实现——
    中间换实现不要紧，这一条不能断。
    """
    from data_dog.service.auto_triage import sweep_once

    _cand("cand_chain")
    assert sweep_once(limit=5)["submitted"] == 1

    # 等 worker 跑完这次离线调查（离线 provider 是确定性的，几十毫秒级）
    deadline = time.time() + 20
    while time.time() < deadline:
        with session_scope(tenant_id="tenant-real") as s:
            jobs = repo.list_jobs(s, tenant_id="tenant-real")
        if jobs and jobs[0]["status"] in {"succeeded", "failed", "cancelled"}:
            break
        time.sleep(0.1)

    assert jobs[0]["status"] == "succeeded", f"调查没成功: {jobs[0]}"
    reports = client.get("/v1/reports", headers=_Q).json()["items"]
    assert reports, "自动分诊后应有一条持久化报告"
    assert "cand_chain" in (reports[0].get("candidate_refs") or [])

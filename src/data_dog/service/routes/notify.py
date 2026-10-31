"""`notify` 域端点：从 create_app 内联定义按域拆出。

函数体一字未改，只把 `@router.x` 换成 `@router.x`；装配在 service/app.py。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ...storage import repository as repo
from ...storage.db import session_scope
from ..deps import require_tenant

router = APIRouter()


@router.post("/v1/alerts/{event_id}/ack", tags=["notify"])
def ack_alert(
    event_id: str,
    tenant: str = Depends(require_tenant),
) -> dict[str, Any]:
    """确认告警（停止升级）：该告警所有 pending 投递置 acked。

    幂等：重复 ack 不会二次改动（第二次改动条数为 0）。被确认意味着有人接手，
    若告警状态允许则一并推进到 `recovering`（转移不合法则只 ack，不硬造状态）。
    """
    from ...alerting.escalation import EscalationEngine
    with session_scope() as s:
        if repo.get_alert(s, event_id, tenant_id=tenant) is None:
            raise HTTPException(status_code=404, detail="告警不存在")
    engine = EscalationEngine()
    acked = engine.ack(tenant_id=tenant, event_id=event_id)
    return {"ok": True, "event_id": event_id, "acked": acked}
@router.get("/v1/oncall", tags=["notify"])
def get_oncall(
    tenant: str = Depends(require_tenant),
    domain: str | None = None,
    at: float | None = None,
) -> dict[str, Any]:
    """当前值班表。`domain` 可选过滤；`at`（epoch 秒）可选指定时刻。

    另给 `resolved`：在 `at`（默认现在）解析出的"当前一线值班人"（无则回退更
    高级别）——这就是告警实际会派给谁。
    """
    from ...alerting.oncall import current_oncall, rows_to_entries
    now = float(at) if at is not None else time.time()
    with session_scope() as s:
        rows = repo.list_rota(s, tenant_id=tenant, domain=domain)
    entries = rows_to_entries(rows)
    resolved = current_oncall(entries, domain=domain, at=now)
    return {"ok": True, "count": len(rows),
            "items": [e.to_dict() for e in entries],
            "resolved": resolved.to_dict() if resolved else None}
@router.put("/v1/oncall", tags=["notify"])
def put_oncall(
    payload: dict[str, Any],
    tenant: str = Depends(require_tenant),
) -> dict[str, Any]:
    """设置一条值班（`{domain, level, assignee, start_at, end_at, channel, target}`）。

    `rota_id` 由 (domain, level, start_at) 确定性派生——同一排班反复 PUT 收敛到
    同一行。`start_at`/`end_at` 为 epoch 秒（`end_at` 须晚于 `start_at`）。
    """
    from ...alerting.oncall import make_rota_id
    body = payload or {}
    try:
        domain = str(body.get("domain") or "*")
        level = int(body.get("level", 1))
        assignee = str(body.get("assignee") or "")
        start_at = float(body["start_at"])
        end_at = float(body["end_at"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=422,
            detail="需含 {domain?, level, assignee, start_at, end_at}（时间为 epoch 秒）"
        ) from None
    if level < 1:
        raise HTTPException(status_code=422, detail="level 须 ≥ 1")
    if end_at <= start_at:
        raise HTTPException(status_code=422, detail="end_at 须晚于 start_at")
    channel = str(body.get("channel") or "webhook")
    target = str(body.get("target") or "")
    rota_id = make_rota_id(domain, level, start_at)
    with session_scope() as s:
        row = repo.upsert_rota(
            s, tenant_id=tenant, rota_id=rota_id, domain=domain,
            level=level, assignee=assignee, start_at=start_at,
            end_at=end_at, channel=channel, target=target)
    return {"ok": True, "rota": row}
@router.delete("/v1/oncall/{rota_id}", tags=["notify"])
def delete_oncall(
    rota_id: str,
    tenant: str = Depends(require_tenant),
) -> dict[str, Any]:
    """删除一条值班条目。不存在 → 404（别把"没删掉"报成成功）。"""
    with session_scope() as s:
        removed = repo.delete_rota(s, tenant_id=tenant, rota_id=rota_id)
    if not removed:
        raise HTTPException(status_code=404, detail="值班条目不存在")
    return {"ok": True, "rota_id": rota_id}


def _channel_state() -> list[dict[str, Any]]:
    """各通知通道的**可用性**——只说"配没配"，绝不回显凭据值。

    凭据（IM webhook URL 里带 token、SMTP 密码）留在环境变量里，不进库、不经 HTTP
    回显：界面只需要知道"这条通道能不能用"，回显完整 URL 等于把 token 送到浏览器
    历史和截图里。要验证真实可用，用 `POST /v1/notify/test` 打一条真消息。
    """
    from ... import settings
    im = bool(settings.im_webhook_url())
    smtp = bool(settings.smtp_host())
    return [
        {"channel": "im", "label": "群机器人（飞书/钉钉/企微）", "configured": im,
         "hint": "DD_IM_WEBHOOK_URL" if not im else ""},
        {"channel": "email", "label": "邮件", "configured": smtp,
         "hint": "DD_SMTP_HOST / DD_SMTP_USER" if not smtp else ""},
        # webhook 的目标来自值班条目本身（每条排班各带 target），没有"全局配置"
        {"channel": "webhook", "label": "通用 Webhook", "configured": True,
         "hint": "目标地址在每条值班条目里单独填"},
    ]


def _rota_problem(entry: Any) -> str:
    """一条值班条目"真发不出去"的原因；能发 → 空串。

    判据只有两件事：通道认识吗、这个通道要的东西齐了吗。全部静态可算（不看网络），
    所以状态端点敢给结论。**真能不能通，仍要靠 `/v1/notify/test` 打一枪**。
    """
    from ... import settings
    ch = str(entry.channel or "").strip().lower()
    if ch == "im":
        return "" if (entry.target or settings.im_webhook_url()) \
            else "通道 im 未配 DD_IM_WEBHOOK_URL（且该条目没单独给 target）"
    if ch == "email":
        if not settings.smtp_host():
            return "通道 email 未配 DD_SMTP_HOST"
        return "" if entry.target else "通道 email 缺少收件地址"
    if ch == "webhook":
        return "" if entry.target else "通道 webhook 缺少目标地址"
    return f"未知通道 {ch!r}"


@router.get("/v1/notify/status", tags=["notify"])
def notify_status(tenant: str = Depends(require_tenant),
                  at: float | None = None) -> dict[str, Any]:
    """通知链路的整体状态：派发开关、升级 sweeper、SLA、通道可用性、**当前是否真能送达**。

    为什么要把这些合成一个端点：值班表页面要一句话回答"我现在排的班，告警真会
    发出去吗"。分散去读环境变量和 `/readyz` 会让运维自己拼，而拼错的代价是"以为
    配好了其实没发"——那是告警系统最不该有的失败方式。

    `ready` 的口径是**端到端**：开关开着 + sweeper 在跑 + 此刻有生效的值班 + 那些
    值班的通道都配得齐。任何一环缺了都 `ready=false` 并在 `reason` 里说是哪一环
    ——"有通道"不等于"有人在值班"，这两件事都要为真。
    """
    from ... import settings
    from ...alerting.oncall import rows_to_entries
    from ..runtime import _get_escalation

    now = float(at) if at is not None else time.time()
    sweeper = _get_escalation()
    enabled = settings.notify_enabled()
    alive = bool(sweeper is not None and sweeper.alive)
    with session_scope() as s:
        rows = repo.list_rota(s, tenant_id=tenant)
    entries = rows_to_entries(rows)
    active = [e for e in entries if e.is_active(now)]
    problems = [{"rota_id": e.rota_id, "assignee": e.assignee,
                 "problem": p} for e in active for p in [_rota_problem(e)] if p]

    if not enabled:
        reason = "派发已关闭（DD_NOTIFY_ENABLED=0）"
    elif sweeper is None or not alive:
        reason = "升级 sweeper 未运行（告警不会自动升级）"
    elif not active:
        reason = "没有任何生效中的值班条目——告警只落库，不会通知到人"
    elif problems:
        reason = f"{len(problems)} 条生效值班的通道配不全，会发送失败"
    else:
        reason = ""

    return {
        "ok": True,
        "enabled": enabled,
        "sweeper_alive": alive,
        "lease_holder": sweeper.holder if sweeper is not None else "",
        "max_level": settings.notify_max_level(),
        "sla_s": {str(lv): settings.notify_sla_for_level(lv)
                  for lv in range(1, settings.notify_max_level() + 1)},
        "sweep_interval_s": settings.notify_sweep_interval_s(),
        "channels": _channel_state(),
        "rota_total": len(entries),
        "rota_active": len(active),
        "rota_problems": problems,
        "ready": reason == "",
        "reason": reason,
    }


@router.post("/v1/notify/test", tags=["notify"])
def test_notify(
    payload: dict[str, Any],
    tenant: str = Depends(require_tenant),
) -> dict[str, Any]:
    """发一条**真实的**测试通知，返回投递结果。

    这是"可选接入"的验收动作：配好环境变量后点一下，就知道到底通不通——比让人
    去读文档猜"我配对了没"可靠得多。走的是与生产派发**同一条** `NotifierRegistry`
    路径，所以测试通过就等于真告警能发出去（唯一的差别是内容为合成告警）。

    `target` 可传（验证某个具体地址），留空则用该通道的环境变量默认值。
    目标地址仍过 SSRF 校验（见 `notifiers._target_allowed`）——测试端点不是绕过
    安全门的后门。
    """
    from ...alerting.notifiers import (
        Notification,
        NotifierRegistry,
        Route,
    )

    channel = str((payload or {}).get("channel") or "im").strip().lower()
    target = str((payload or {}).get("target") or "").strip()
    note = Notification(
        event_id="test",
        subject="[TEST] DataDog 通知通道连通性测试",
        body=("这是一条测试消息，由告警页「发送测试」触发。\n"
              "收到说明该通道可用；没收到请检查环境变量与网络。"),
        payload={"event_id": "test", "severity": "info", "source": "data_dog",
                 "summary": "通知通道连通性测试", "component_ref": "notify.test",
                 "device_ref": "", "recommended_actions": [], "investigation_id": "",
                 "run_log_path": "", "run_log_url": ""},
    )
    route = Route(channel=channel, target=target, assignee="测试", level=1)
    result = NotifierRegistry.default().send(note, route=route)
    return {"ok": result.ok, "channel": channel, "detail": result.detail,
            "receipt": result.receipt}


@router.get("/v1/notifications", tags=["notify"])
def list_notifications(
    tenant: str = Depends(require_tenant),
    event_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """投递记录（审计）：每次通知尝试一行，含状态/值班人/ack 截止。

    可按 `event_id` / `status` 过滤。这是回答"这条告警到底通知到谁、确认了没"
    的落点。
    """
    with session_scope() as s:
        rows = repo.list_deliveries(s, tenant_id=tenant,
                                    event_id=event_id, status=status,
                                    limit=limit)
    return {"ok": True, "count": len(rows), "items": rows}

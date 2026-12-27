"""Admin-only storage inventory and controlled SQLite snapshot operations."""
from __future__ import annotations

import os
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request

from ... import audit
from ..admin_data import manage

router = APIRouter()
BodyData = Annotated[Any, Body()]


def _run(request: Request, action: str, payload: Any = None, key: str = "") -> dict[str, Any]:
    tenant = os.getenv("DD_ADMIN_TENANT", "").strip()
    if not tenant or tenant == "-" or not os.getenv("DD_ADMIN_DIR", "").strip():
        raise HTTPException(404, "管理端未启用")
    admin = getattr(request.state, "admin", None)
    if not isinstance(admin, dict) or admin.get("tenant") != tenant:
        raise HTTPException(403, "无权访问该站点")
    actor = admin.get("username")
    if not isinstance(actor, str) or not actor.strip():
        raise HTTPException(403, "管理身份无效")
    outcome, reason = audit.OUTCOME_ERROR, "internal"
    detail: dict[str, Any] = {}
    try:
        if admin.get("role") != "admin":
            raise HTTPException(403, "仅管理员可访问数据管理")
        if request.query_params or (payload is not None and not isinstance(payload, dict)):
            raise HTTPException(422, "请求参数无效")
        if action not in ("preview", "cleanup") and payload:
            raise HTTPException(422, "此操作不接受附加参数")
        result = manage(tenant, actor, action, payload or {}, key)
        detail = {k: result[k] for k in ("id", "removed", "days", "bytes") if k in result}
        if action == "preview":
            detail["candidates"] = len(result["ids"])
        outcome, reason = audit.OUTCOME_ALLOWED, ""
        return {"ok": True, **result}
    except HTTPException as exc:
        outcome = audit.OUTCOME_DENIED if exc.status_code < 500 else audit.OUTCOME_ERROR
        reason = f"http_{exc.status_code}"
        raise
    except Exception:
        raise HTTPException(503, "数据操作未完成，请检查存储权限、可用空间及数据库状态") from None
    finally:
        if action != "overview":
            audit.record(action="admin.data." + action, outcome=outcome, reason=reason,
                         actor=actor, tenant_id=tenant, detail=detail)


@router.get("/v1/admin/data", tags=["admin"])
def overview(request: Request):
    return _run(request, "overview")


@router.post("/v1/admin/data/backups", tags=["admin"])
def create(request: Request, payload: BodyData = None):
    return _run(request, "create", payload)


@router.post("/v1/admin/data/backups/{backup_id}/verify", tags=["admin"])
def verify(request: Request, backup_id: str, payload: BodyData = None):
    return _run(request, "verify", payload, backup_id)


@router.post("/v1/admin/data/backups/{backup_id}/drill", tags=["admin"])
def drill(request: Request, backup_id: str, payload: BodyData = None):
    return _run(request, "drill", payload, backup_id)


@router.post("/v1/admin/data/cleanup/preview", tags=["admin"])
def preview(request: Request, payload: BodyData = None):
    return _run(request, "preview", payload)


@router.post("/v1/admin/data/cleanup", tags=["admin"])
def cleanup(request: Request, payload: BodyData = None):
    return _run(request, "cleanup", payload)

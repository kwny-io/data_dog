"""Admin-only settings for the bound site."""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import ValidationError

from ... import audit
from .. import admin_settings as config

router = APIRouter()


def _admin(request: Request):
    root = config.directory()
    if root is None:
        raise HTTPException(404, "管理设置未启用")
    user = getattr(request.state, "admin", None)
    if (
        not isinstance(user, dict)
        or user.get("role") != "admin"
        or user.get("tenant") != os.environ["DD_ADMIN_TENANT"].strip()
        or not isinstance(user.get("username"), str)
        or not user["username"].strip()
    ):
        raise HTTPException(403, "仅本站管理员可访问系统设置")
    return root, user


@router.get("/v1/admin/settings")
def read_settings(request: Request):
    root, _ = _admin(request)
    try:
        return config.read_settings(root)
    except (OSError, ValueError):
        raise HTTPException(503, "暂时无法读取设置，请联系运维人员检查配置") from None


@router.put("/v1/admin/settings")
def update_settings(request: Request, body: Any = Body(None)):
    root, user = _admin(request)
    detail = {}
    outcome = audit.OUTCOME_DENIED
    try:
        try:
            draft = config.SettingsFile.model_validate(body)
        except ValidationError:
            raise HTTPException(422, "请检查设置项、数据类型和取值范围") from None
        try:
            result, changed = config.save_settings(root, draft)
        except config.Conflict:
            raise HTTPException(409, "设置已更新，请重新读取后再保存") from None
        except (OSError, ValueError):
            outcome = audit.OUTCOME_ERROR
            raise HTTPException(503, "无法保存设置，请联系运维人员检查配置") from None
        detail = {"version": result["version"], "fields": changed}
        outcome = audit.OUTCOME_ALLOWED
        return result
    finally:
        audit.record(
            action="admin.settings.update",
            outcome=outcome,
            actor=user["username"],
            tenant_id=user["tenant"],
            target="settings",
            detail=detail,
        )

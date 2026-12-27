"""Single-site deployment inventory. Authentication is supplied by the admin middleware."""
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

from ..admin_versions import snapshot

router = APIRouter()


@router.get("/v1/admin/versions", tags=["admin"])
def versions(request: Request, response: Response):
    directory = Path(os.environ.get("DD_ADMIN_DIR", ""))
    tenant = os.environ.get("DD_ADMIN_TENANT", "").strip()
    if not tenant or not directory.is_absolute() or not directory.is_dir():
        raise HTTPException(404, "版本管理未启用")
    admin = getattr(request.state, "admin", None)
    if (not isinstance(admin, dict) or admin.get("role") != "admin"
            or not admin.get("username") or admin.get("tenant") != tenant):
        raise HTTPException(403, "没有访问权限")
    response.headers["Cache-Control"] = "no-store"
    return snapshot(directory)

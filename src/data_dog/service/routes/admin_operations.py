"""System operations. The management middleware owns login and site binding."""

from fastapi import APIRouter, HTTPException, Request, Response

from ..admin_operations import snapshot

router = APIRouter()


@router.get("/v1/admin/operations")
def operations(request: Request, response: Response):
    admin = getattr(request.state, "admin", None)
    if not isinstance(admin, dict) or admin.get("role") not in ("admin", "device"):
        raise HTTPException(status_code=403, detail="无权查看系统运维")
    tenant = admin.get("tenant")
    if not isinstance(tenant, str) or not tenant.strip() or len(tenant) > 80:
        raise HTTPException(status_code=403, detail="未绑定站点")
    response.headers["Cache-Control"] = "private, no-store"
    return snapshot(tenant)

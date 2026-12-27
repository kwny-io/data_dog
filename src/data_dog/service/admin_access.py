"""Site account policy. Existing API keys are checked before the console session."""
from __future__ import annotations

import os
import re
from contextvars import ContextVar
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import audit

router = APIRouter()
_current: ContextVar[dict | None] = ContextVar("site_account", default=None)
_ROLES = frozenset({"admin", "device", "dispatcher", "technician", "reviewer", "viewer"})
_REPORTS = _ROLES - {"device"}
_PAGES = {
    "settings": {"admin"}, "users": {"admin"}, "data": {"admin"},
    "versions": {"admin"}, "audit": {"admin"}, "operations": {"admin", "device"},
    "reports": _REPORTS,
}
_PREFIX = "/v1/admin/"
_LOGIN = _PREFIX + "login"
_SESSION = _PREFIX + "session"
_LOGOUT = _PREFIX + "logout"
_ORDER = re.compile(r"/v1/fleet/orders(?:/[^/]+)?")
_ACK = re.compile(r"/v1/alerts/[^/]+/ack")
_DEVICE = re.compile(r"/v1/fleet/devices/[^/]+/(?:asset|plan|cycles(?:/[^/]+)?)")


def enabled() -> bool:
    # Partial configuration must never silently reopen the anonymous development mode.
    return "DD_ADMIN_DIR" in os.environ or "DD_ADMIN_TENANT" in os.environ


def _configured(tenant: str) -> bool:
    directory = Path(os.environ.get("DD_ADMIN_DIR", ""))
    return bool(tenant and tenant == tenant.strip() and directory.is_absolute()
                and directory.is_dir() and not any(
                    name in os.environ for name in ("DD_ORDER_ACCESS", "DD_ORDER_PROXY_TOKEN")
                ))


def account() -> dict | None:
    """Verified principal, scoped to this request and propagated to sync endpoints."""
    return _current.get()


def allowed(role: str, method: str, path: str) -> bool:
    """The API is authoritative. Unlisted administrative resources fail closed."""
    if role not in _ROLES:
        return False
    if path == _LOGOUT:
        return method == "POST"
    if path.startswith(_PREFIX):
        page = path[len(_PREFIX):].split("/", 1)[0]
        return role in _PAGES.get(page, ()) and (
            method in ("GET", "HEAD") or role == "admin"
        )
    if path == "/v1/audit" or path.startswith(("/v1/keys", "/v1/tenant", "/v1/state")):
        return role == "admin"
    if method in ("GET", "HEAD"):
        return True
    if _ORDER.fullmatch(path):
        return method == "POST" and role in {"dispatcher", "admin", "reviewer", "technician"}
    if path == "/v1/oncall":
        return method == "PUT" and role in {"admin", "dispatcher"}
    if _ACK.fullmatch(path):
        return method == "POST" and role in {"admin", "dispatcher", "technician"}
    if role == "admin":
        return True
    if method != "POST":
        return False
    if role == "device":
        return path in {"/v1/fleet/devices", "/v1/fleet/setup/check", "/v1/fleet/collect",
                        "/v1/fleet/maintenance/schedules"} or bool(_DEVICE.fullmatch(path))
    if role == "dispatcher":
        return bool(re.fullmatch(r"/v1/fleet/warnings/[^/]+/(ack|order|notify)", path)) or (
            path in {"/v1/investigations", "/v1/fleet/maintenance/approve"}
        )
    if role == "technician":
        return path in {"/v1/investigations", "/v1/feedback"}
    if role == "reviewer":
        return bool(re.fullmatch(r"/v1/fleet/devices/[^/]+/labels", path))
    return False


def _reject(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": "denied" if status < 500 else "unavailable",
                         "detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


async def _account_audit(tenant: str, actor: str, action: str, status: int) -> None:
    # The account store retains its transaction history. Mirror a sanitized
    # event into the site's business audit feed without request bodies.
    outcome = (audit.OUTCOME_ALLOWED if status < 400 else
               audit.OUTCOME_DENIED if status < 500 else audit.OUTCOME_ERROR)
    await run_in_threadpool(audit.record, action="admin.account." + action, tenant_id=tenant,
                            actor=actor, outcome=outcome, target="users",
                            reason="" if status < 400 else f"http_{status}")


async def site_guard(request: Request, call_next):
    path = request.scope["path"].rstrip("/")
    if path in ("/healthz", "/readyz") or request.method == "OPTIONS":
        return await call_next(request)
    if not enabled():
        if path.startswith(_PREFIX) and path != _SESSION:
            return _reject(403, "尚未启用本站管理账号")
        return await call_next(request)

    tenant = os.environ.get("DD_ADMIN_TENANT", "")
    if not _configured(tenant):
        return _reject(503, "请检查管理目录、站点编号，并确认未同时开启旧版工单身份代理")
    if request.headers.getlist("x-tenant-id") != [tenant]:
        return _reject(403, "本站账号仅适用于配置的租户")
    from .admin_users import authenticate_session

    if path == _LOGIN and request.method == "POST":
        response = await call_next(request)
        issued = response.headers.get("x-dd-session-token")
        user = await run_in_threadpool(authenticate_session, tenant, issued) if issued else None
        await _account_audit(tenant, (user or {}).get("username", "anonymous"),
                             "login", response.status_code)
        return response

    tokens = request.headers.getlist("x-dd-admin-session")
    principal = None
    if len(tokens) == 1 and 0 < len(tokens[0]) <= 512:
        try:
            principal = await run_in_threadpool(authenticate_session, tenant, tokens[0])
        except Exception:
            return _reject(503, "管理账号服务暂不可用")
    if path == _SESSION and request.method == "GET":
        request.state.admin = principal
        return await call_next(request)
    if not principal or principal.get("tenant") != tenant:
        return _reject(401, "请登录本站账号")
    if not allowed(principal["role"], request.method, path):
        await run_in_threadpool(
            audit.record, action="admin.access", tenant_id=tenant,
            actor=principal["username"], outcome=audit.OUTCOME_DENIED,
            target=path.split("/")[2][:60] if path.startswith("/v1/") else "site", reason="role",
        )
        return _reject(403, "该账号没有执行此操作的权限")
    request.state.admin = principal
    token = _current.set(principal)
    try:
        response = await call_next(request)
        if request.method in ("POST", "PUT") and (
            path.startswith(_PREFIX + "users") or path == _LOGOUT
        ):
            action = ("logout" if path == _LOGOUT else "change" if request.method == "PUT"
                      else "password" if path.endswith("/password")
                      else "revoke" if path.endswith("/revoke") else "create")
            await _account_audit(tenant, principal["username"], action, response.status_code)
        return response
    finally:
        _current.reset(token)


@router.get(_SESSION)
def session(request: Request) -> dict:
    """No secret is ever returned in a session probe."""
    who = getattr(request.state, "admin", None)
    if not who:
        return {"enabled": enabled(), "authenticated": False, "pages": []}
    from .admin_settings import get_refresh_seconds

    return {
        "enabled": True, "authenticated": True,
        "username": who["username"], "role": who["role"], "tenant": who["tenant"],
        "pages": [page for page, roles in _PAGES.items() if who["role"] in roles],
        "refresh_seconds": get_refresh_seconds(),
    }


def site_routers() -> list[APIRouter]:
    from .routes import (
        admin_data,
        admin_operations,
        admin_reports,
        admin_settings,
        admin_users,
        admin_versions,
    )

    return [router, admin_users.router, admin_settings.router, admin_operations.router,
            admin_data.router, admin_reports.router, admin_versions.router]

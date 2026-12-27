"""Account routes behind the console's central authorization middleware."""

from functools import wraps
from typing import Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from .. import admin_users as accounts

router = APIRouter()
_ERRORS = {
    401: "denied",
    403: "denied",
    404: "not_found",
    409: "version_conflict",
    422: "invalid_input",
    429: "rate_limited",
    503: "unavailable",
}


def _response(handler):
    @wraps(handler)
    def endpoint(*args, **kwargs):
        headers = {"Cache-Control": "no-store"}
        try:
            result = handler(*args, **kwargs)
        except accounts.AccountError as exc:
            if exc.retry_after:
                headers["Retry-After"] = str(exc.retry_after)
            return JSONResponse(
                {"ok": False, "error": _ERRORS[exc.status], "reason": exc.reason},
                status_code=exc.status,
                headers=headers,
            )
        if isinstance(result, JSONResponse):
            return result
        return JSONResponse(result, headers=headers)

    return endpoint


def _admin(request: Request) -> tuple[str, str]:
    actor = getattr(request.state, "admin", None)
    if not isinstance(actor, dict) or not actor.get("username"):
        raise accounts.AccountError("session_required", 401)
    if actor.get("role") != "admin" or actor.get("tenant") != accounts.site_tenant():
        raise accounts.AccountError("admin_required", 403)
    return actor["tenant"], actor["username"]


def _fields(data: Any, allowed: set[str], required: set[str]) -> None:
    # A nested Pydantic validation error can echo the original password body.
    # Validate the untyped JSON here and expose only fixed error codes.
    if not isinstance(data, dict) or not required <= data.keys() <= allowed:
        raise accounts.AccountError("invalid_input")


@router.post("/v1/admin/login")
@_response
def login(data: Any = Body(default=None)):
    fields = {"username", "password"}
    _fields(data, fields, fields)
    identity, token = accounts.login(accounts.site_tenant(), data["username"], data["password"])
    return JSONResponse(
        identity, headers={"X-DD-Session-Token": token, "Cache-Control": "no-store"}
    )


@router.post("/v1/admin/logout")
@_response
def logout(request: Request):
    tokens = request.headers.getlist("X-DD-Admin-Session")
    tenant = accounts.site_tenant()
    identity = accounts.authenticate_session(tenant, tokens[0]) if len(tokens) == 1 else None
    if not identity:
        raise accounts.AccountError("session_required", 401)
    accounts.logout(tenant, identity["username"], tokens[0])
    return {"ok": True}


@router.get("/v1/admin/users")
@_response
def users(request: Request):
    return accounts.list_users(*_admin(request))


@router.post("/v1/admin/users")
@_response
def create_user(request: Request, data: Any = Body(default=None)):
    tenant, actor = _admin(request)
    fields = {"username", "role", "password"}
    _fields(data, fields, fields)
    accounts.create_user(tenant, actor, data["username"], data["role"], data["password"])
    return {"ok": True}


@router.put("/v1/admin/users/{username}")
@_response
def change_user(request: Request, username: str, data: Any = Body(default=None)):
    tenant, actor = _admin(request)
    _fields(data, {"role", "enabled", "revision"}, set())
    accounts.change_user(tenant, actor, username, data)
    return {"ok": True}


@router.post("/v1/admin/users/{username}/password")
@_response
def reset_password(request: Request, username: str, data: Any = Body(default=None)):
    tenant, actor = _admin(request)
    _fields(data, {"password", "revision"}, {"password"})
    accounts.change_user(tenant, actor, username, data)
    return {"ok": True}


@router.post("/v1/admin/users/{username}/revoke")
@_response
def revoke_sessions(request: Request, username: str, data: Any = Body(default=None)):
    tenant, actor = _admin(request)
    data = {} if data is None else data
    _fields(data, {"revision"}, set())
    accounts.change_user(tenant, actor, username, {**data, "revoke": True})
    return {"ok": True}

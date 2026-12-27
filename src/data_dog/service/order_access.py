"""Shared operator identity and work-order policy, in addition to the API's tenant gate."""

from __future__ import annotations

import json
import os
import re
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from starlette.datastructures import Headers

from .. import settings
from .deps import _api_key_ok

_TOKEN = "X-DD-Order-Token"
_USER = "X-DD-Order-User"
_LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}")
_ROLE = {"assign": "dispatcher", "repair": "technician", "pass": "reviewer", "return": "reviewer"}


def _headers(request: Request) -> Headers:
    # Keep credentials out of request models, OpenAPI examples and validation errors.
    return request.headers


OrderHeaders = Annotated[Headers | None, Depends(_headers)]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _policy(raw: str, token: str) -> dict[str, dict[str, list[str]]]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise ValueError
    if token in (settings.api_key(), settings.ops_token()) or any(
        token == key.secret for keys in settings.tenant_keyring().values() for key in keys
    ):
        raise ValueError
    policy = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(policy, dict) or not policy:
        raise ValueError
    for tenant, users in policy.items():
        if not tenant or tenant != tenant.strip() or not isinstance(users, dict) or not users:
            raise ValueError
        for user, roles in users.items():
            if not _LOGIN.fullmatch(user) or user == token:
                raise ValueError
            if not isinstance(roles, list) or not roles or any(r not in _ROLE.values() for r in roles):
                raise ValueError
    return policy


def resolve_operator(
    tenant: str, headers: Headers | None,
) -> tuple[str, dict[str, list[str]]] | None:
    """Return the verified login and this tenant's policy, or None in legacy mode."""
    from .admin_access import account

    principal = account()
    if principal:
        from .admin_users import list_members

        if tenant != principal["tenant"]:
            raise HTTPException(403, "操作人租户不匹配")
        active = list_members(tenant)
        actor = principal["username"]
        if active.get(actor) != principal["role"]:
            raise HTTPException(403, "账号已变更，请重新登录")
        # The site administrator can dispatch, but cannot sign off a repair.
        return actor, {name: ["dispatcher" if role == "admin" else role]
                       for name, role in active.items()}
    raw = os.getenv("DD_ORDER_ACCESS")
    token = os.getenv("DD_ORDER_PROXY_TOKEN")
    if raw is None and token is None and (headers is None or (_TOKEN not in headers and _USER not in headers)):
        return None
    try:
        policy = _policy(raw or "", token or "")
    except (ValueError, RecursionError):
        raise HTTPException(503, "人员授权配置缺失或无效") from None

    if headers is None or headers.getlist("X-Tenant-Id") != [tenant]:
        raise HTTPException(403, "操作人租户身份无效")
    tokens, actors = headers.getlist(_TOKEN), headers.getlist(_USER)
    if len(tokens) != 1 or not _api_key_ok(tokens[0], token or "") or len(actors) != 1:
        raise HTTPException(403, "缺少可信操作人身份")
    actor = actors[0]
    members = policy.get(tenant, {})
    if actor not in members:
        raise HTTPException(403, "操作人无权访问该租户")
    return actor, members


def authorize_order(tenant: str, headers: Headers | None, action: str, assignee: str = "") -> str | None:
    operator = resolve_operator(tenant, headers)
    if operator is None:
        return None
    actor, members = operator
    roles = members[actor]
    # Any configured member may open an unassigned ticket. Creation with an
    # owner is an assignment and has the exact same policy as a later assign.
    if action != "create" and _ROLE.get(action) not in roles:
        raise HTTPException(403, "无权执行该工单操作")
    if assignee and "technician" not in members.get(assignee, ()):
        raise HTTPException(403, "负责人须为本租户的维修人员")
    return actor


def check_participant(actor: str, action: str, details: dict[str, Any]) -> None:
    """Check against the stored revision, never the owner in a change request."""
    owner = details.get("owner")
    if action == "repair" and actor != owner:
        raise HTTPException(403, "仅工单负责人可提交维修")
    if action in ("pass", "return"):
        repair: dict[str, Any] = next(
            (e for e in reversed(details["history"]) if e["action"] == "repair"), {}
        )
        technician = repair.get("actor")
        if not isinstance(technician, str) or not _LOGIN.fullmatch(technician):
            raise HTTPException(403, "缺少可信维修人记录，无法复检")
        if actor.casefold() in (str(owner).casefold(), technician.casefold()):
            raise HTTPException(403, "负责人和维修人不能复检自己的工单")

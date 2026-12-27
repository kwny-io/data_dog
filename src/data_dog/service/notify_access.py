"""Notification write access via the existing authenticated operator chain."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from starlette.datastructures import Headers

from .. import audit
from .order_access import resolve_operator

Action = Literal["oncall.put", "alert.ack"]
_ALLOWED = {"oncall.put": {"dispatcher"}, "alert.ack": {"dispatcher", "technician"}}


@dataclass
class NotifyWrite:
    actor: str | None = None
    resource_id: str = ""
    acked: int | None = None


@contextmanager
def notify_write(
    tenant: str, headers: Headers | None, action: Action,
) -> Iterator[NotifyWrite]:
    """Record only verified identities, safe identifiers and the final result.

    Write the audit after the business transaction exits, including rollback.
    Never copy headers, request bodies, exception text or delivery details.
    """
    operation = NotifyWrite()
    outcome, reason = audit.OUTCOME_ERROR, "internal"
    try:
        operator = resolve_operator(tenant, headers)
        if operator is not None:
            actor, members = operator
            operation.actor = actor
            if not _ALLOWED[action].intersection(members[actor]):
                raise HTTPException(403, "无权执行该通知操作")
        yield operation
        outcome, reason = audit.OUTCOME_ALLOWED, ""
    except HTTPException as exc:
        outcome = audit.OUTCOME_DENIED if exc.status_code < 500 else audit.OUTCOME_ERROR
        reason = f"http_{exc.status_code}"
        raise
    finally:
        audit.record(
            tenant_id=tenant, action=action, actor=operation.actor or "anonymous",
            outcome=outcome, reason=reason, target=operation.resource_id,
            detail={"acked": operation.acked} if operation.acked is not None else {},
        )

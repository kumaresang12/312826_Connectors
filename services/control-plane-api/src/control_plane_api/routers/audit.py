"""Audit-log read API.

Endpoints:

- `GET /v1/audit` \u2014 list audit records (paginated, newest first),
  optionally filtered by `tenant_id`, `actor`, `action`, `resource_type`.

The write side lives in :mod:`control_plane_api.audit` \u2014 mutating
endpoints call `audit.record(...)` after their write succeeds. This
router is deliberately **read-only**: audit is append-only, and giving
it a mutation surface would defeat the point.

`tenant_id` is stored in `AuditRecord.detail['tenant_id']` today (to
avoid a schema migration), and surfaced back to callers as a
first-class field in `AuditRecordOut`.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.authz import ScopedTenantDep
from control_plane_api.deps import RepoDep

router = APIRouter(prefix="/v1/audit", tags=["audit"])


class AuditRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    at: datetime
    actor: str
    action: str
    resource_type: str
    resource_id: str
    tenant_id: str | None = None
    detail: dict[str, object] = Field(default_factory=dict)


class AuditListResponse(BaseModel):
    """Paginated response envelope.

    `next_cursor` is opaque to clients: pass it back verbatim as
    `cursor` to fetch the next page. `null` means the last page.
    """

    items: list[AuditRecordOut]
    next_cursor: str | None = None


def _project(r: object) -> AuditRecordOut:
    # ``r`` is an ``AuditRecord``; use dict access so we don't have to
    # import the record type here (keeps this module tiny and
    # test-mockable).
    detail: dict[str, object] = dict(getattr(r, "detail", {}) or {})
    tenant_id_val = detail.get("tenant_id")
    return AuditRecordOut(
        id=r.id,  # type: ignore[attr-defined]
        at=r.at,  # type: ignore[attr-defined]
        actor=r.actor,  # type: ignore[attr-defined]
        action=r.action,  # type: ignore[attr-defined]
        resource_type=r.resource_type,  # type: ignore[attr-defined]
        resource_id=r.resource_id,  # type: ignore[attr-defined]
        tenant_id=str(tenant_id_val) if isinstance(tenant_id_val, str) else None,
        detail=detail,
    )


@router.get("", response_model=AuditListResponse)
async def list_audit(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
    actor: str | None = Query(default=None),
    action: str | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = Query(default=None),
) -> AuditListResponse:
    """List audit records, newest first.

    All filters are ANDed. Pagination is cursor-based on `at desc`:
    the response's `next_cursor` is the ISO-8601 timestamp of the
    oldest row returned; pass it back as `cursor` to page.
    """

    all_rows = await repo.list_audit()
    # Newest first.
    all_rows = sorted(all_rows, key=lambda r: r.at, reverse=True)

    # Apply cursor: only rows strictly older than `cursor` (exclusive)
    # to guarantee forward progress even if two rows share `at`.
    if cursor is not None:
        try:
            cursor_dt = datetime.fromisoformat(cursor)
        except ValueError:
            cursor_dt = None
        if cursor_dt is not None:
            all_rows = [r for r in all_rows if r.at < cursor_dt]

    def _match(r: object) -> bool:
        if actor is not None and getattr(r, "actor") != actor:
            return False
        if action is not None and getattr(r, "action") != action:
            return False
        if resource_type is not None and getattr(r, "resource_type") != resource_type:
            return False
        if tenant_id is not None:
            detail = getattr(r, "detail", {}) or {}
            if detail.get("tenant_id") != tenant_id:
                return False
        return True

    filtered = [r for r in all_rows if _match(r)]

    # Slice `limit + 1` to know whether there's a next page.
    window = filtered[: limit + 1]
    items = [_project(r) for r in window[:limit]]
    next_cursor: str | None = None
    if len(window) > limit:
        next_cursor = items[-1].at.isoformat()

    return AuditListResponse(items=items, next_cursor=next_cursor)

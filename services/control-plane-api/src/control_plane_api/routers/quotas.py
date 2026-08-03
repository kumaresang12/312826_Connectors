"""Per-tenant quota administration (Phase 5.2).

Endpoints:

* ``GET  /v1/tenants/{tenant_id}/quota``
      Return every override registered for this tenant. The special
      ``connector = None`` key is surfaced under the JSON key
      ``"_default"`` so the shape is a plain dict.

* ``PUT  /v1/tenants/{tenant_id}/quota``
      Upsert the tenant-wide default (``connector=None``).

* ``PUT  /v1/tenants/{tenant_id}/quota/{connector}``
      Upsert a per-connector override.

* ``DELETE /v1/tenants/{tenant_id}/quota``
      Delete the tenant-wide default.

* ``DELETE /v1/tenants/{tenant_id}/quota/{connector}``
      Delete a per-connector override.

Every mutation appends an audit-log row (``quota.set`` /
``quota.delete``) so the platform's compliance story stays coherent
with the rest of the control plane.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from control_plane_api import audit
from control_plane_api.deps import (
    IdentityDep,
    QuotaRegistryDep,
    RepoDep,
)
from control_plane_api.http_errors import NOT_FOUND

router = APIRouter(prefix="/v1/tenants", tags=["quotas"])


class QuotaIn(BaseModel):
    """Request body for quota upserts."""

    capacity: float = Field(..., gt=0.0)
    refill_rate: float = Field(..., gt=0.0)


class QuotaOut(BaseModel):
    """Single quota row as returned to clients."""

    capacity: float
    refill_rate: float


class TenantQuotaSnapshot(BaseModel):
    """All quotas for a tenant.

    * ``default`` (if present) is the tenant-wide fallback.
    * ``connectors`` maps ``connector name -> QuotaOut``.
    """

    default: QuotaOut | None = None
    connectors: dict[str, QuotaOut] = Field(default_factory=dict)


def _to_out(quota: Any) -> QuotaOut:
    return QuotaOut(capacity=quota.capacity, refill_rate=quota.refill_rate)


async def _require_tenant(repo: Any, tenant_id: str) -> None:
    if await repo.get_tenant(tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")


def _build_tenant_quota(body: QuotaIn) -> Any:
    """Construct a ``scheduler.TenantQuota`` without importing at module load."""
    from scheduler import TenantQuota

    return TenantQuota(capacity=body.capacity, refill_rate=body.refill_rate)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@router.get(
    "/{tenant_id}/quota",
    response_model=TenantQuotaSnapshot,
    responses=NOT_FOUND,
)
async def get_tenant_quotas(
    tenant_id: str,
    repo: RepoDep,
    registry: QuotaRegistryDep,
) -> TenantQuotaSnapshot:
    await _require_tenant(repo, tenant_id)
    entries = await registry.list_for_tenant(tenant_id)
    snapshot = TenantQuotaSnapshot()
    for connector, quota in entries.items():
        out = _to_out(quota)
        if connector is None:
            snapshot.default = out
        else:
            snapshot.connectors[connector] = out
    return snapshot


# ---------------------------------------------------------------------------
# Writes — tenant-wide default
# ---------------------------------------------------------------------------


@router.put(
    "/{tenant_id}/quota",
    response_model=QuotaOut,
    responses=NOT_FOUND,
)
async def put_tenant_default_quota(
    tenant_id: str,
    body: QuotaIn,
    repo: RepoDep,
    registry: QuotaRegistryDep,
    actor: IdentityDep,
    request: Request,
) -> QuotaOut:
    await _require_tenant(repo, tenant_id)
    quota = _build_tenant_quota(body)
    await registry.set(tenant_id, None, quota)
    await audit.record(
        repo,
        actor=actor,
        action="quota.set",
        resource_type="tenant.quota",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        detail={
            "scope": "default",
            "capacity": body.capacity,
            "refill_rate": body.refill_rate,
        },
        bus=request.app.state.event_bus,
    )
    return _to_out(quota)


@router.delete(
    "/{tenant_id}/quota",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def delete_tenant_default_quota(
    tenant_id: str,
    repo: RepoDep,
    registry: QuotaRegistryDep,
    actor: IdentityDep,
    request: Request,
) -> None:
    await _require_tenant(repo, tenant_id)
    removed = await registry.delete(tenant_id, None)
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="quota not set")
    await audit.record(
        repo,
        actor=actor,
        action="quota.delete",
        resource_type="tenant.quota",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        detail={"scope": "default"},
        bus=request.app.state.event_bus,
    )


# ---------------------------------------------------------------------------
# Writes — per-connector override
# ---------------------------------------------------------------------------


@router.put(
    "/{tenant_id}/quota/{connector}",
    response_model=QuotaOut,
    responses=NOT_FOUND,
)
async def put_tenant_connector_quota(
    tenant_id: str,
    connector: str,
    body: QuotaIn,
    repo: RepoDep,
    registry: QuotaRegistryDep,
    actor: IdentityDep,
    request: Request,
) -> QuotaOut:
    await _require_tenant(repo, tenant_id)
    quota = _build_tenant_quota(body)
    await registry.set(tenant_id, connector, quota)
    await audit.record(
        repo,
        actor=actor,
        action="quota.set",
        resource_type="tenant.quota",
        resource_id=f"{tenant_id}/{connector}",
        tenant_id=tenant_id,
        detail={
            "scope": "connector",
            "connector": connector,
            "capacity": body.capacity,
            "refill_rate": body.refill_rate,
        },
        bus=request.app.state.event_bus,
    )
    return _to_out(quota)


@router.delete(
    "/{tenant_id}/quota/{connector}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def delete_tenant_connector_quota(
    tenant_id: str,
    connector: str,
    repo: RepoDep,
    registry: QuotaRegistryDep,
    actor: IdentityDep,
    request: Request,
) -> None:
    await _require_tenant(repo, tenant_id)
    removed = await registry.delete(tenant_id, connector)
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="quota not set")
    await audit.record(
        repo,
        actor=actor,
        action="quota.delete",
        resource_type="tenant.quota",
        resource_id=f"{tenant_id}/{connector}",
        tenant_id=tenant_id,
        detail={"scope": "connector", "connector": connector},
        bus=request.app.state.event_bus,
    )

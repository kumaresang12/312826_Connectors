"""Tenant CRUD."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from control_plane_api import audit
from control_plane_api.authz import require_permission
from control_plane_api.deps import IdentityDep, RepoDep
from control_plane_api.http_errors import CREATE_RESPONSES, NOT_FOUND
from control_plane_api.records import TenantRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.schemas import TenantCreate, TenantOut

router = APIRouter(prefix="/v1/tenants", tags=["tenants"])


@router.post(
    "",
    response_model=TenantOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_RESPONSES,
    dependencies=[Depends(require_permission("tenants:write"))],
)
async def create_tenant(
    body: TenantCreate,
    repo: RepoDep,
    actor: IdentityDep,
) -> TenantRecord:
    record = TenantRecord(id=body.id, display_name=body.display_name)
    try:
        created = await repo.create_tenant(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e
    await audit.record(
        repo,
        actor=actor,
        action="tenant.create",
        resource_type="tenant",
        resource_id=body.id,
        detail={"display_name": body.display_name},
    )
    return created


@router.get("", response_model=list[TenantOut])
async def list_tenants(repo: RepoDep) -> list[TenantRecord]:
    return await repo.list_tenants()


@router.get("/{tenant_id}", response_model=TenantOut, responses=NOT_FOUND)
async def get_tenant(tenant_id: str, repo: RepoDep) -> TenantRecord:
    tenant = await repo.get_tenant(tenant_id)
    if tenant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")
    return tenant

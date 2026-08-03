"""Secret-reference registry (metadata only; never secret values)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from control_plane_api import audit
from control_plane_api.authz import (
    ScopedTenantDep,
    require_permission,
    require_tenant_match,
)
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.http_errors import CREATE_WITH_FK_RESPONSES
from control_plane_api.records import SecretRefRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.schemas import SecretRefCreate, SecretRefOut

router = APIRouter(prefix="/v1/secrets/refs", tags=["secrets"])


@router.post(
    "",
    response_model=SecretRefOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_WITH_FK_RESPONSES,
    dependencies=[Depends(require_permission("secrets:write"))],
)
async def create_secret_ref(
    body: SecretRefCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> SecretRefRecord:
    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")

    record = SecretRefRecord(tenant_id=body.tenant_id, alias=body.alias, uri=body.uri)
    try:
        created = await repo.create_secret_ref(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e

    await audit.record(
        repo,
        actor=actor,
        action="secret_ref.create",
        resource_type="secret_ref",
        resource_id=created.id,
        # Log the tenant+alias but NOT the URI field/fragment (defense-in-depth).
        detail={"tenant_id": body.tenant_id, "alias": body.alias},
    )
    return created


@router.get("", response_model=list[SecretRefOut])
async def list_secret_refs(
    repo: RepoDep, tenant_id: ScopedTenantDep
) -> list[SecretRefRecord]:
    return await repo.list_secret_refs(tenant_id=tenant_id)

"""Role + role-binding endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from control_plane_api import audit
from control_plane_api.authz import (
    ScopedTenantDep,
    require_permission,
    require_tenant_match,
)
from control_plane_api.deps import IdentityDep, PrincipalDep, RepoDep
from control_plane_api.http_errors import CREATE_RESPONSES, CREATE_WITH_FK_RESPONSES
from control_plane_api.records import RoleBindingRecord, RoleRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.schemas import (
    RoleBindingCreate,
    RoleBindingOut,
    RoleCreate,
    RoleOut,
)

router = APIRouter(prefix="/v1/rbac", tags=["rbac"])


@router.post(
    "/roles",
    response_model=RoleOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_RESPONSES,
    dependencies=[Depends(require_permission("rbac:write"))],
)
async def create_role(
    body: RoleCreate,
    repo: RepoDep,
    actor: IdentityDep,
) -> RoleRecord:
    record = RoleRecord(
        id=body.id, description=body.description, permissions=list(body.permissions)
    )
    try:
        created = await repo.create_role(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e
    await audit.record(
        repo,
        actor=actor,
        action="role.create",
        resource_type="role",
        resource_id=body.id,
        detail={"permissions": body.permissions},
    )
    return created


@router.get("/roles", response_model=list[RoleOut])
async def list_roles(repo: RepoDep) -> list[RoleRecord]:
    return await repo.list_roles()


@router.post(
    "/bindings",
    response_model=RoleBindingOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_WITH_FK_RESPONSES,
    dependencies=[Depends(require_permission("rbac:write"))],
)
async def create_binding(
    body: RoleBindingCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> RoleBindingRecord:
    require_tenant_match(principal, body.tenant_id)
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")
    if await repo.get_role(body.role_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="role not found")

    record = RoleBindingRecord(
        tenant_id=body.tenant_id, principal=body.principal, role_id=body.role_id
    )
    try:
        created = await repo.create_binding(record)
    except DuplicateError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(e)) from e
    await audit.record(
        repo,
        actor=actor,
        action="role_binding.create",
        resource_type="role_binding",
        resource_id=created.id,
        detail={
            "tenant_id": body.tenant_id,
            "principal": body.principal,
            "role_id": body.role_id,
        },
    )
    return created


@router.get("/bindings", response_model=list[RoleBindingOut])
async def list_bindings(
    repo: RepoDep, tenant_id: ScopedTenantDep
) -> list[RoleBindingRecord]:
    return await repo.list_bindings(tenant_id=tenant_id)

"""Console-friendly path aliases (Phase A of the web-console API plan).

The web-console page inventory (``docs/web-console/Web_page.md``) uses paths that
read naturally to an operator, sometimes different from the shipped
service surface:

* ``/v1/secret-refs``            aliases ``/v1/secrets/refs`` (secrets router).
* ``/v1/waves/{id}:graduate``    aliases ``/v1/graduation/{id}/apply``.
* ``/v1/waves/{id}:reject``      aliases ``/v1/graduation/{id}/reject``
  (bundled here because the console UI groups them together).

The aliases are **thin re-routes**, not proxies: they delegate to the
same in-process handler that backs the original path, so behaviour,
audit trail, and metrics are identical. Only the OpenAPI surface
grows.

``/v1/connectors/{id}:execute`` — deliberately NOT aliased here.

The northbound-rest surface is ``POST /v1/connections/{id}/actions/{capability}``
where the capability is in the path. The console alias in Web_page.md
drops the capability, which requires the (Phase B) connector-instance
model to know the default capability of an instance. The alias will
land in :mod:`connectors` router in Phase B — see
``docs/web-console/web-console-api-plan.md`` §5.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from control_plane_api.authz import (
    ScopedTenantDep,
    require_permission,
)
from control_plane_api.deps import (
    GraduationStoreDep,
    IdentityDep,
    PrincipalDep,
    RepoDep,
)
from control_plane_api.http_errors import CREATE_WITH_FK_RESPONSES, NOT_FOUND, merge
from control_plane_api.records import SecretRefRecord
from control_plane_api.routers.graduation import (
    GraduationDecisionRequest,
    GraduationRecordOut,
)
from control_plane_api.routers.graduation import (
    apply_ as _graduation_apply,
)
from control_plane_api.routers.graduation import (
    reject as _graduation_reject,
)
from control_plane_api.routers.graduation import (
    rollback as _graduation_rollback,
)
from control_plane_api.routers.secrets import create_secret_ref as _create_secret_ref
from control_plane_api.routers.secrets import list_secret_refs as _list_secret_refs
from control_plane_api.schemas import SecretRefCreate, SecretRefOut

router = APIRouter(tags=["aliases"])


# ---------------------------------------------------------------------------
# /v1/secret-refs  -> /v1/secrets/refs
# ---------------------------------------------------------------------------


@router.get(
    "/v1/secret-refs",
    response_model=list[SecretRefOut],
    summary="List secret references (alias for /v1/secrets/refs)",
)
async def list_secret_refs_alias(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
) -> list[SecretRefRecord]:
    """Console-friendly hyphenated alias.

    Delegates to :func:`control_plane_api.routers.secrets.list_secret_refs`
    so both paths return the same rows in the same order.
    """

    return await _list_secret_refs(repo=repo, tenant_id=tenant_id)


@router.post(
    "/v1/secret-refs",
    response_model=SecretRefOut,
    status_code=201,
    responses=CREATE_WITH_FK_RESPONSES,
    summary="Create secret reference (alias for /v1/secrets/refs)",
    dependencies=[Depends(require_permission("secrets:write"))],
)
async def create_secret_ref_alias(
    body: SecretRefCreate,
    repo: RepoDep,
    actor: IdentityDep,
    principal: PrincipalDep,
) -> SecretRefRecord:
    return await _create_secret_ref(
        body=body, repo=repo, actor=actor, principal=principal
    )


# ---------------------------------------------------------------------------
# /v1/waves/{id}:graduate  -> /v1/graduation/{id}/apply
# /v1/waves/{id}:reject    -> /v1/graduation/{id}/reject
# ---------------------------------------------------------------------------
#
# The colon-suffix pattern is the "custom method" style used by
# Google's AIP-136 and works fine in FastAPI (starlette parses it as
# part of the path segment). The console URL is unambiguous because
# ``:graduate`` and ``:reject`` are not valid graduation ids.


@router.post(
    "/v1/waves/{graduation_id}:graduate",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND),
    summary="Graduate a wave (alias for /v1/graduation/{id}/apply)",
)
async def graduate_wave(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    """Console-friendly alias for ``POST /v1/graduation/{id}/apply``.

    Semantics are identical to the underlying handler — this only
    changes the URL the SPA calls.
    """

    return await _graduation_apply(
        graduation_id=graduation_id,
        body=body,
        store=store,
        actor=actor,
        request=request,
    )


@router.post(
    "/v1/waves/{graduation_id}:reject",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND),
    summary="Reject a wave graduation (alias for /v1/graduation/{id}/reject)",
)
async def reject_wave(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    return await _graduation_reject(
        graduation_id=graduation_id,
        body=body,
        store=store,
        actor=actor,
        request=request,
    )


# ---------------------------------------------------------------------------
# /v1/waves/{id}:rollback  -> /v1/graduation/{id}/rollback  (Phase C)
# ---------------------------------------------------------------------------


@router.post(
    "/v1/waves/{graduation_id}:rollback",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND),
    summary="Roll back an approved wave (alias for /v1/graduation/{id}/rollback)",
)
async def rollback_wave(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    """Console-friendly alias for ``POST /v1/graduation/{id}/rollback``.

    Semantics are identical to the underlying handler; the state
    machine only allows the transition when the target is currently
    APPROVED (Phase C extension of the graduation record model).
    """

    return await _graduation_rollback(
        graduation_id=graduation_id,
        body=body,
        store=store,
        actor=actor,
        request=request,
    )


__all__ = ["router"]

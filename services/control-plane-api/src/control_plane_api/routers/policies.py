"""Policy evaluation endpoint.

Routes:

- `POST /v1/policies/evaluate` — evaluate a decision request. When the
  body includes `bundle`, the request is routed to the deny-by-default
  `cf-policy` engine (tenant-scoped, with `_global` fallback); when it
  omits `bundle`, we fall back to the legacy `OPAClient` so existing
  callers keep working.
- `PUT/GET/DELETE /v1/policies/bundles/{name}` — CRUD over bundles.
  Tenant scope is carried on the body (or query string for GETs) so
  the URL layout stays flat and cache-friendly.

Deny-by-default is enforced by `PolicyEngine.evaluate` itself: missing
bundle, unknown package, or no matching `allow` rule all resolve to
`allow=False`.
"""

from __future__ import annotations

from cf_policy import PolicyBundle, PolicyCompileError
from cf_policy.engine import resolve_bundle_id
from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import ValidationError

from control_plane_api import audit
from control_plane_api.deps import IdentityDep, OPADep, PolicyEngineDep
from control_plane_api.http_errors import BAD_REQUEST, NOT_FOUND
from control_plane_api.schemas import (
    PolicyBundleOut,
    PolicyBundleUpsert,
    PolicyEvaluateRequest,
    PolicyEvaluateResponse,
)

router = APIRouter(prefix="/v1/policies", tags=["policies"])


@router.post(
    "/evaluate",
    response_model=PolicyEvaluateResponse,
    responses=BAD_REQUEST,
)
async def evaluate(
    body: PolicyEvaluateRequest,
    opa: OPADep,
    engine: PolicyEngineDep,
) -> PolicyEvaluateResponse:
    if body.bundle:
        decision = await engine.evaluate(
            tenant_id=body.tenant_id,
            bundle=body.bundle,
            package=body.package,
            payload=body.input,
        )
    else:
        decision = await opa.evaluate(body.package, body.input)
    return PolicyEvaluateResponse(allow=decision.allow, reasons=list(decision.reasons))


@router.put(
    "/bundles/{name}",
    response_model=PolicyBundleOut,
    status_code=status.HTTP_200_OK,
    responses=BAD_REQUEST,
)
async def upsert_bundle(
    name: str,
    body: PolicyBundleUpsert,
    engine: PolicyEngineDep,
    request: Request,
    actor: IdentityDep,
) -> PolicyBundleOut:
    """Create or replace a bundle. Rejects malformed Rego with 400."""

    bundle_id = resolve_bundle_id(body.tenant_id, name)
    try:
        bundle = PolicyBundle(
            id=bundle_id,
            tenant_id=body.tenant_id,
            description=body.description,
            package=body.package,
            source=body.source,
        )
    except ValidationError as e:
        # `PolicyBundle.id` has a stricter pattern than the URL path param;
        # unicode / oversized `{name}` values fail here rather than at the
        # request-body layer.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid bundle name: {name!r}",
        ) from e
    try:
        await engine.compile_bundle(bundle)
    except PolicyCompileError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid policy bundle: {e}",
        ) from e
    # compile_bundle() succeeded — persist to the store.
    # (The engine also caches the compiled program under `bundle_id`.)
    await engine.store.put(bundle)
    await audit.write_audit(
        request,
        actor=actor,
        action="policy_bundle.upsert",
        resource_type="policy_bundle",
        resource_id=bundle.id,
        tenant_id=body.tenant_id,
        detail={"package": body.package, "description": body.description},
    )
    return PolicyBundleOut.model_validate(bundle)


@router.get(
    "/bundles/{name}",
    response_model=PolicyBundleOut,
    responses=NOT_FOUND,
)
async def get_bundle(
    name: str,
    engine: PolicyEngineDep,
    tenant_id: str | None = Query(default=None),
) -> PolicyBundleOut:
    bundle_id = resolve_bundle_id(tenant_id, name)
    found = await engine.store.get(bundle_id)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"bundle not found: {bundle_id}",
        )
    return PolicyBundleOut.model_validate(found)


@router.delete(
    "/bundles/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def delete_bundle(
    name: str,
    engine: PolicyEngineDep,
    request: Request,
    actor: IdentityDep,
    tenant_id: str | None = Query(default=None),
) -> None:
    bundle_id = resolve_bundle_id(tenant_id, name)
    deleted = await engine.store.delete(bundle_id)
    engine.invalidate(bundle_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"bundle not found: {bundle_id}",
        )
    await audit.write_audit(
        request,
        actor=actor,
        action="policy_bundle.delete",
        resource_type="policy_bundle",
        resource_id=bundle_id,
        tenant_id=tenant_id,
    )


@router.get("/bundles", response_model=list[PolicyBundleOut])
async def list_bundles(
    engine: PolicyEngineDep,
    tenant_id: str | None = Query(default=None),
    include_global: bool = Query(default=True),
) -> list[PolicyBundleOut]:
    listed = await engine.store.list(
        tenant_id=tenant_id, include_global=include_global
    )
    return [PolicyBundleOut.model_validate(b) for b in listed]
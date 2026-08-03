"""FastAPI routers for the policy plane."""

from __future__ import annotations

from cf_authz import CheckRequest as FGACheckRequest
from cf_authz import Tuple as FGATuple
from cf_policy import PolicyEngine
from cf_policy.errors import PolicyCompileError
from fastapi import APIRouter, HTTPException, Request

from policy_plane.schemas import (
    AuthzCheckRequest,
    AuthzCheckResponse,
    PolicyEvaluateRequest,
    PolicyEvaluateResponse,
)

router = APIRouter()


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/v1/authz/check", response_model=AuthzCheckResponse)
async def authz_check(
    request: Request, body: AuthzCheckRequest
) -> AuthzCheckResponse:
    client = request.app.state.fga_client
    fga_req = FGACheckRequest(
        tuple=FGATuple(
            user=body.tuple.user,
            relation=body.tuple.relation,
            object=body.tuple.object,
        ),
        contextual_tuples=tuple(
            FGATuple(user=t.user, relation=t.relation, object=t.object)
            for t in body.contextual_tuples
        ),
    )
    resp = await client.check(fga_req)
    return AuthzCheckResponse(allowed=resp.allowed, reason=resp.reason)


@router.post("/v1/policy/evaluate", response_model=PolicyEvaluateResponse)
async def policy_evaluate(
    request: Request, body: PolicyEvaluateRequest
) -> PolicyEvaluateResponse:
    engine: PolicyEngine = request.app.state.policy_engine
    try:
        decision = await engine.evaluate(
            tenant_id=body.tenant_id,
            bundle=body.bundle,
            package=body.package,
            payload=body.payload,
        )
    except PolicyCompileError as exc:
        # Bundle authored badly — the correct fix is on the operator's
        # side, so surface it as a 422 rather than swallowing to a deny.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return PolicyEvaluateResponse(
        allow=decision.allow, reasons=decision.reasons
    )


__all__ = ["router"]

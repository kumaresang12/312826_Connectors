"""Action + run routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Path, Response, status
from fastapi.responses import JSONResponse

from northbound_rest.deps import (
    DispatcherDep,
    IdempotencyDep,
    IdentityDep,
    RegistryDep,
)
from northbound_rest.dispatcher import (
    ConnectionNotFound,
    DispatchRateLimited,
)
from northbound_rest.schemas import ActionRequest, ProblemDetail, RunHandle, RunView

router = APIRouter(prefix="/v1", tags=["actions"])


_CAPABILITY_PATTERN = r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$"


def _problem(
    status_code: int, *, title: str, detail: str, code: str, **extra: object
) -> JSONResponse:
    body = ProblemDetail(title=title, detail=detail, code=code, extra=dict(extra))
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
        media_type="application/problem+json",
    )


@router.post(
    "/connections/{connection_id}/actions/{capability}",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=RunHandle,
    responses={
        400: {"model": ProblemDetail, "description": "Missing/invalid Idempotency-Key."},
        404: {"model": ProblemDetail, "description": "Connection not found."},
        429: {"model": ProblemDetail, "description": "Rate limited; see Retry-After."},
    },
)
async def dispatch_action(
    dispatcher: DispatcherDep,
    _identity: IdentityDep,
    idempotency_key: IdempotencyDep,
    body: ActionRequest,
    connection_id: str = Path(..., min_length=1, max_length=128),
    capability: str = Path(..., pattern=_CAPABILITY_PATTERN),
) -> Response:
    if not idempotency_key:
        return _problem(
            status.HTTP_400_BAD_REQUEST,
            title="Missing Idempotency-Key",
            detail="Every action dispatch must carry an Idempotency-Key header.",
            code="idempotency_key_required",
        )

    try:
        view = await dispatcher.dispatch(
            connection_id=connection_id,
            capability=capability,
            idempotency_key=idempotency_key,
            principal=_identity,
            body=body,
        )
    except ConnectionNotFound:
        return _problem(
            status.HTTP_404_NOT_FOUND,
            title="Connection not found",
            detail=f"No connection with id {connection_id!r}.",
            code="connection_not_found",
        )
    except DispatchRateLimited as exc:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content=ProblemDetail(
                title="Rate limited",
                detail="Scheduler token bucket exhausted for this (tenant, connector).",
                code="rate_limited",
                extra={"retry_after_seconds": exc.retry_after_seconds},
            ).model_dump(mode="json"),
            media_type="application/problem+json",
            headers={"Retry-After": f"{max(1, int(exc.retry_after_seconds)):d}"},
        )

    handle = RunHandle(
        run_id=view.run_id,
        status=view.status,
        tenant=view.tenant,
        connection_id=view.connection_id,
        capability=view.capability,
        idempotency_key=view.idempotency_key,
        created_at=view.created_at,
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=handle.model_dump(mode="json"),
    )


@router.get(
    "/runs/{run_id}",
    response_model=RunView,
    responses={404: {"model": ProblemDetail, "description": "Run not found."}},
)
async def get_run(
    registry: RegistryDep,
    _identity: IdentityDep,
    run_id: str = Path(..., min_length=1, max_length=128),
) -> Response:
    view = await registry.get(run_id)
    if view is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No run with id {run_id!r}.",
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=view.model_dump(mode="json"),
    )


__all__ = ["router"]

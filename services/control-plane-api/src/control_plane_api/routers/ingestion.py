"""On-demand ingestion trigger proxy (Playground control tower).

The Temporal ingestion lane normally starts itself (auto-schedules +
reconcile loop). This router lets the console start a corpus backfill/delta
on demand by proxying to the ingestion worker's in-process HTTP trigger
(``CF_CONTROL_INGESTION_URL`` → ``ingestion`` service, default
``http://ingestion-worker:8092``).

Endpoints
---------
* ``GET  /v1/ingestion/corpora``  — corpora the worker has registered live.
* ``POST /v1/ingestion/trigger``  — start one corpus workflow; returns the
  Temporal workflow id + the deterministic console run id (202 Accepted).

Isolation: the target ``tenant`` is taken from the *verified principal*, not
the request body, so a caller can only trigger ingestion for its own tenant.
When ``CF_CONTROL_INGESTION_URL`` is unset every endpoint returns a clean
503 ``ProblemDetail`` (mirrors the other proxy routers).
"""

from __future__ import annotations

from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.deps import TenantDep
from control_plane_api.http_errors import UPSTREAM_RESPONSES
from control_plane_api.settings import get_settings

router = APIRouter(prefix="/v1/ingestion", tags=["ingestion"])


class IngestTriggerIn(BaseModel):
    """Start one Enterprise Memory ingestion (backfill/delta) for a corpus."""

    model_config = ConfigDict(extra="forbid")

    connector: str = Field(..., min_length=1, max_length=128)
    corpus: str = Field(..., min_length=1, max_length=128)
    #: ``backfill`` | ``delta`` | ``auto`` (auto = full first, then delta).
    mode: str = Field(default="auto", pattern=r"^(backfill|delta|auto)$")
    connector_version: str | None = Field(default=None, max_length=64)
    since: str | None = Field(default=None, max_length=256)


class IngestTriggerOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workflow_id: str
    run_id: str
    corpus: str
    mode: str


def _get_or_build_client(request: Request) -> httpx.AsyncClient | None:
    settings = get_settings()
    if not settings.ingestion_url:
        return None
    client: httpx.AsyncClient | None = getattr(
        request.app.state, "ingestion_client", None
    )
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.ingestion_url.rstrip("/"),
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
        )
        request.app.state.ingestion_client = client
    return client


async def close_ingestion_client(app: Any) -> None:
    client = getattr(app.state, "ingestion_client", None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # pragma: no cover - defensive
            pass


def _unconfigured() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=ProblemDetail(
            title="Service Unavailable",
            detail=(
                "Ingestion trigger URL is not configured "
                "(set CF_CONTROL_INGESTION_URL)."
            ),
            code="ingestion_not_configured",
        ).model_dump(mode="json"),
    )


def _upstream_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=504,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail="The ingestion service did not respond in time.",
                code="ingestion_timeout",
            ).model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=502,
        content=ProblemDetail(
            title="Bad Gateway",
            detail=f"Cannot reach the ingestion service: {exc}",
            code="ingestion_unreachable",
        ).model_dump(mode="json"),
    )


def _forward_upstream(resp: httpx.Response) -> JSONResponse:
    """Pass an upstream error body through with its status preserved."""
    try:
        body = resp.json()
    except ValueError:  # pragma: no cover - non-JSON upstream body
        body = {"detail": resp.text}
    return JSONResponse(status_code=resp.status_code, content=body)


@router.get(
    "/corpora",
    responses=UPSTREAM_RESPONSES,
    summary="List ingestion corpora the worker has registered",
)
async def list_corpora(request: Request) -> Any:
    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    try:
        resp = await client.get("/v1/corpora")
    except httpx.HTTPError as exc:
        return _upstream_error(exc)
    if resp.status_code >= 400:
        return _forward_upstream(resp)
    return resp.json()


@router.post(
    "/trigger",
    response_model=IngestTriggerOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses=UPSTREAM_RESPONSES,
    summary="Trigger an ingestion backfill/delta for a corpus",
)
async def trigger_ingestion(
    body: IngestTriggerIn, request: Request, tenant: TenantDep
) -> Any:
    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    # Tenant comes from the verified principal — never the request body —
    # so a caller can only ingest into its own tenant.
    effective_tenant = tenant or "dev"
    payload = {
        "tenant": effective_tenant,
        "connector": body.connector,
        "corpus": body.corpus,
        "mode": body.mode,
        "connector_version": body.connector_version,
        "since": body.since,
    }
    try:
        resp = await client.post("/v1/trigger", json=payload)
    except httpx.HTTPError as exc:
        return _upstream_error(exc)
    if resp.status_code >= 400:
        return _forward_upstream(resp)
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=resp.json())


__all__ = [
    "IngestTriggerIn",
    "IngestTriggerOut",
    "close_ingestion_client",
    "router",
]

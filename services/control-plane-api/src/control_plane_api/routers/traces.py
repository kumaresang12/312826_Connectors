"""Traces proxy (Phase C of the web-console API plan).

Web_page.md §10 asks for ``GET /v1/traces?run=<run_id>`` on the
console gateway. Traces themselves live in Tempo (or a Jaeger-compat
backend) -- this router adapts the console's ``run_id`` filter to the
upstream's TraceQL / tag-search API.

Endpoints
---------

* ``GET /v1/traces?run=<run_id>&limit=<n>`` -- search for traces
  tagged with ``cf.run.id=<run_id>``. Returns a bounded list of
  ``TraceSummary`` rows.
* ``GET /v1/traces/{trace_id}`` -- fetch a single trace by id;
  streams the upstream body verbatim as ``application/json`` (the
  console's trace viewer consumes Tempo's own JSON shape).

Design notes
------------

1. **Tempo first, Jaeger fallback.** The default upstream is Tempo's
   HTTP API (``/api/search`` + ``/api/traces/{id}``). Jaeger exposes a
   compatible shape at ``/api/traces?service=&tags=…``; operators
   point ``CF_CONTROL_TEMPO_URL`` at whichever they run.
2. **``cf.run.id`` is the pivot tag.** ``northbound-rest`` and the
   runtime worker already emit spans with this tag (see Phase 15
   observability wiring), so the search-by-run flow works today.
3. **No response transformation** on the trace-detail endpoint. The
   console's trace viewer is (deliberately) a thin wrapper over
   Tempo's / Jaeger's own JSON; re-shaping it here would drop span
   attributes the viewer needs.
"""

from __future__ import annotations

from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import NOT_FOUND, UPSTREAM_RESPONSES, merge
from control_plane_api.settings import get_settings

router = APIRouter(prefix="/v1/traces", tags=["traces"])


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class TraceSummary(BaseModel):
    """One row of a search result.

    Tempo's ``/api/search`` returns ``{traces: [{traceID, rootServiceName,
    rootTraceName, startTimeUnixNano, durationMs}, ...]}``. We project
    to a stable snake_case shape for the console.
    """

    model_config = ConfigDict(extra="ignore")

    trace_id: str
    root_service: str | None = None
    root_operation: str | None = None
    start_time_unix_nano: str | None = Field(
        default=None,
        description="Preserved as a string; Tempo returns a 19-digit int that overflows JavaScript's Number precision.",
    )
    duration_ms: float | None = None


class TraceSearchResponse(BaseModel):
    traces: list[TraceSummary] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Client lifecycle
# ---------------------------------------------------------------------------


def _get_or_build_client(request: Request) -> httpx.AsyncClient | None:
    settings = get_settings()
    if not settings.tempo_url:
        return None
    client: httpx.AsyncClient | None = getattr(request.app.state, "tempo_client", None)
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.tempo_url.rstrip("/"),
            timeout=httpx.Timeout(15.0, connect=3.0),
            follow_redirects=False,
        )
        request.app.state.tempo_client = client
    return client


async def close_tempo_client(app: Any) -> None:
    client = getattr(app.state, "tempo_client", None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # pragma: no cover
            pass


def _unconfigured() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content=ProblemDetail(
            title="Service Unavailable",
            detail="Tempo URL is not configured (set CF_CONTROL_TEMPO_URL).",
            code="tempo_not_configured",
        ).model_dump(mode="json"),
    )


def _upstream_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=504,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail="Tempo did not respond in time.",
                code="tempo_timeout",
            ).model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=502,
        content=ProblemDetail(
            title="Bad Gateway",
            detail=f"Cannot reach Tempo: {exc}",
            code="tempo_unreachable",
        ).model_dump(mode="json"),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=TraceSearchResponse,
    responses=UPSTREAM_RESPONSES,
    summary="Search traces by run id",
)
async def search_traces(
    request: Request,
    run: str = Query(..., alias="run", min_length=1, max_length=128),
    limit: int = Query(20, ge=1, le=200),
) -> Any:
    """Search Tempo for traces tagged with ``cf.run.id=<run>``.

    Tempo's ``/api/search`` takes a ``tags`` query in the ``key=val``
    form (space-separated for multiple tags). We restrict to the
    single ``cf.run.id`` tag; sophisticated queries are Grafana's job.
    """

    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    try:
        resp = await client.get(
            "/api/search",
            params=[("tags", f"cf.run.id={run}"), ("limit", str(limit))],
        )
    except httpx.HTTPError as exc:
        return _upstream_error(exc)
    if resp.status_code >= 400:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Tempo returned {resp.status_code}",
                code="tempo_error",
                extra={"upstream_status": resp.status_code},
            ).model_dump(mode="json"),
        )
    payload = resp.json() or {}
    raw_traces = payload.get("traces") or []
    summaries: list[TraceSummary] = []
    for item in raw_traces:
        summaries.append(
            TraceSummary(
                trace_id=str(item.get("traceID", "")),
                root_service=item.get("rootServiceName"),
                root_operation=item.get("rootTraceName"),
                start_time_unix_nano=(
                    str(item["startTimeUnixNano"])
                    if item.get("startTimeUnixNano") is not None
                    else None
                ),
                duration_ms=item.get("durationMs"),
            )
        )
    return TraceSearchResponse(traces=summaries).model_dump(mode="json")


@router.get(
    "/{trace_id}",
    responses=merge(NOT_FOUND, UPSTREAM_RESPONSES),
    summary="Fetch one trace by id (raw Tempo/Jaeger JSON)",
)
async def get_trace(
    trace_id: str = Path(..., pattern=r"^[a-f0-9]{16,32}$"),
    *,
    request: Request,
) -> Any:
    """Return Tempo's raw trace JSON, unshaped.

    The console's trace viewer consumes Tempo's native ``batches`` /
    ``resourceSpans`` layout, so we forward the body verbatim rather
    than projecting it. Tempo caps responses at a few MB by default;
    we still stream via ``httpx`` for safety.
    """

    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    try:
        resp = await client.get(f"/api/traces/{trace_id}")
    except httpx.HTTPError as exc:
        return _upstream_error(exc)
    if resp.status_code == 404:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="trace not found"
        )
    if resp.status_code >= 400:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Tempo returned {resp.status_code}",
                code="tempo_error",
            ).model_dump(mode="json"),
        )
    return resp.json()


__all__ = ["TraceSearchResponse", "TraceSummary", "close_tempo_client", "router"]

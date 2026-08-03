"""Alertmanager proxy (Phase C of the web-console API plan).

Endpoints
---------

* ``GET /v1/alerts``          -- list every alert Alertmanager currently
  knows about (active + silenced + suppressed).
* ``GET /v1/alerts/active``   -- only alerts whose state is ``active``.
* ``GET /v1/alerts/{fingerprint}`` -- single alert lookup.

Design
------

Alertmanager exposes a stable v2 REST API at ``/api/v2/alerts``. The
gateway forwards to it verbatim and applies a small projection so the
console never sees Alertmanager's snake_cased-but-inconsistent shape --
it sees the ``AlertOut`` DTO documented in this file.

Fault-tolerance:

* If :attr:`Settings.alertmanager_url` is unset, every endpoint
  returns a 503 with ``ProblemDetail.code == 'alertmanager_not_configured'``.
* Timeouts and connect failures are converted to 502/504 with a
  ``ProblemDetail`` body, mirroring the pattern in
  :mod:`control_plane_api.routers.proxy`.

The client is created lazily on first request (rather than at app
startup like ``build_proxy_clients``) so tests that never touch the
alerts router don't pay a background connection cost. A per-app
:class:`httpx.AsyncClient` is memoised on ``app.state.alertmanager_client``
and closed by :func:`close_alertmanager_client`.
"""

from __future__ import annotations

from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import NOT_FOUND, UPSTREAM_RESPONSES, merge
from control_plane_api.settings import get_settings

router = APIRouter(prefix="/v1/alerts", tags=["alerts"])


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class AlertStatus(BaseModel):
    """Projection of the Alertmanager ``status`` sub-object.

    Alertmanager v2 returns a nested ``{state, silencedBy, inhibitedBy}``
    shape; we forward the interesting pieces and drop the rest so the
    wire schema is stable if upstream evolves.
    """

    model_config = ConfigDict(extra="ignore")

    state: str = Field(
        default="active",
        description="One of ``active``, ``suppressed``, ``unprocessed``.",
    )
    silenced_by: list[str] = Field(default_factory=list)
    inhibited_by: list[str] = Field(default_factory=list)


class AlertOut(BaseModel):
    """Console-facing alert row.

    Deliberately narrower than Alertmanager's own schema:

    * ``fingerprint`` is the stable alert id (Alertmanager computes it
      from the label set).
    * ``labels`` + ``annotations`` are forwarded verbatim.
    * ``severity`` is lifted out of ``labels`` for convenience (the
      Grafana dashboards + the console badge use it).
    * ``starts_at`` / ``ends_at`` are ISO-8601 strings.
    """

    model_config = ConfigDict(extra="ignore")

    fingerprint: str
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: str
    ends_at: str | None = None
    generator_url: str | None = None
    status: AlertStatus = Field(default_factory=AlertStatus)
    severity: str | None = None


# ---------------------------------------------------------------------------
# Client lifecycle
# ---------------------------------------------------------------------------


def _get_or_build_client(request: Request) -> httpx.AsyncClient | None:
    """Return the memoised Alertmanager client (or ``None`` if unconfigured).

    Kept lazy so `create_app` doesn't open a socket per unused
    upstream. Attached to ``app.state`` for parity with the other
    proxy clients (see :func:`close_alertmanager_client`).
    """

    settings = get_settings()
    if not settings.alertmanager_url:
        return None
    client: httpx.AsyncClient | None = getattr(
        request.app.state, "alertmanager_client", None
    )
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.alertmanager_url.rstrip("/"),
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
        )
        request.app.state.alertmanager_client = client
    return client


async def close_alertmanager_client(app: Any) -> None:
    """Close the memoised client on app shutdown."""

    client = getattr(app.state, "alertmanager_client", None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # pragma: no cover - defensive
            pass


def _unconfigured() -> JSONResponse:
    problem = ProblemDetail(
        title="Service Unavailable",
        detail="Alertmanager URL is not configured (set CF_CONTROL_ALERTMANAGER_URL).",
        code="alertmanager_not_configured",
    )
    return JSONResponse(status_code=503, content=problem.model_dump(mode="json"))


def _upstream_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, httpx.TimeoutException):
        return JSONResponse(
            status_code=504,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail="Alertmanager did not respond in time.",
                code="alertmanager_timeout",
            ).model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=502,
        content=ProblemDetail(
            title="Bad Gateway",
            detail=f"Cannot reach Alertmanager: {exc}",
            code="alertmanager_unreachable",
        ).model_dump(mode="json"),
    )


# ---------------------------------------------------------------------------
# Projection helpers
# ---------------------------------------------------------------------------


def _project(raw: dict[str, Any]) -> AlertOut:
    """Coerce one Alertmanager v2 alert into our ``AlertOut``.

    Alertmanager returns camelCase keys (``startsAt``, ``endsAt``,
    ``generatorURL``); we normalise to snake_case here so the
    console schema is Python-friendly.
    """

    labels = raw.get("labels") or {}
    status_raw = raw.get("status") or {}
    status_obj = AlertStatus(
        state=status_raw.get("state", "active"),
        silenced_by=list(status_raw.get("silencedBy") or []),
        inhibited_by=list(status_raw.get("inhibitedBy") or []),
    )
    return AlertOut(
        fingerprint=str(raw.get("fingerprint", "")),
        labels={str(k): str(v) for k, v in labels.items()},
        annotations={
            str(k): str(v)
            for k, v in (raw.get("annotations") or {}).items()
        },
        starts_at=str(raw.get("startsAt", "")),
        ends_at=raw.get("endsAt"),
        generator_url=raw.get("generatorURL"),
        status=status_obj,
        severity=labels.get("severity"),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=list[AlertOut],
    responses=UPSTREAM_RESPONSES,
    summary="List alerts from Alertmanager",
)
async def list_alerts(
    request: Request,
    active: bool = False,
    silenced: bool = True,
    inhibited: bool = True,
    filter: str | None = None,
) -> Any:
    """Proxy ``GET /api/v2/alerts`` on Alertmanager.

    Query parameters mirror the upstream API where they make sense:

    * ``active`` -- if true, ask upstream for only ``state=active``
      alerts by disabling ``silenced``/``inhibited`` inclusion.
    * ``filter`` -- a single Alertmanager matcher string (e.g.
      ``severity="critical"``); repeated matchers should be
      comma-separated per the v2 spec.
    """

    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    params: list[tuple[str, str]] = []
    if active:
        # Alertmanager v2 uses positive filters; "only active" means
        # explicitly opting out of silenced/inhibited entries.
        params.append(("silenced", "false"))
        params.append(("inhibited", "false"))
    else:
        params.append(("silenced", "true" if silenced else "false"))
        params.append(("inhibited", "true" if inhibited else "false"))
    if filter:
        params.append(("filter", filter))

    try:
        resp = await client.get("/api/v2/alerts", params=params)
    except httpx.HTTPError as exc:
        return _upstream_error(exc)

    if resp.status_code >= 400:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Alertmanager returned {resp.status_code}",
                code="alertmanager_error",
                extra={"upstream_status": resp.status_code},
            ).model_dump(mode="json"),
        )
    payload = resp.json()
    if not isinstance(payload, list):  # pragma: no cover - defensive
        return []
    return [_project(item).model_dump(mode="json") for item in payload]


@router.get(
    "/active",
    response_model=list[AlertOut],
    responses=UPSTREAM_RESPONSES,
    summary="List only currently-active alerts",
)
async def list_active_alerts(request: Request) -> Any:
    """Shortcut for ``GET /v1/alerts?active=true``."""

    return await list_alerts(request, active=True, silenced=False, inhibited=False)


@router.get(
    "/{fingerprint}",
    response_model=AlertOut,
    responses=merge(NOT_FOUND, UPSTREAM_RESPONSES),
    summary="Look up a single alert by fingerprint",
)
async def get_alert(
    fingerprint: str = Path(..., pattern=r"^[a-f0-9]{8,64}$"),
    *,
    request: Request,
) -> Any:
    """Filter the list by fingerprint upstream-side.

    Alertmanager v2 doesn't expose a by-fingerprint GET, so we ask
    for the whole list and pick the match. The list is bounded (the
    system-wide alert count) and rarely exceeds 10^3, so this is fine.
    """

    client = _get_or_build_client(request)
    if client is None:
        return _unconfigured()
    try:
        resp = await client.get("/api/v2/alerts")
    except httpx.HTTPError as exc:
        return _upstream_error(exc)
    if resp.status_code >= 400:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Alertmanager returned {resp.status_code}",
                code="alertmanager_error",
            ).model_dump(mode="json"),
        )
    for raw in resp.json() or []:
        if str(raw.get("fingerprint")) == fingerprint:
            return _project(raw).model_dump(mode="json")
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail="alert not found"
    )


__all__ = ["AlertOut", "AlertStatus", "close_alertmanager_client", "router"]

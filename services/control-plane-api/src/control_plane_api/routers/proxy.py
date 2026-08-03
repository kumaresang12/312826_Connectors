"""Console-gateway reverse proxy (Phase A of the web-console API plan).

Purpose
-------

The console SPA hits a single origin — this service — for every REST
call. Satellite services (``dlq-replay``, ``approvals``,
``schema-registry-proxy``, ``northbound-webhooks``, ``dlp``,
``northbound-rest``) live behind that origin. This router forwards
requests from a "console prefix" (say ``/v1/dlq``) to the actual
satellite path (``/v1/dlq`` on ``$dlq_replay_url``), so the SPA never
learns internal DNS names.

Design invariants
-----------------

1. **Declarative table.** Every proxied path is a
   :class:`ProxyRoute` row in :data:`_ROUTES`; no ad-hoc URL rewriting
   elsewhere. Adding a new upstream = adding one row + one setting.
2. **Path rewrite is explicit.** ``local_prefix`` and ``upstream_prefix``
   are separate; the rewrite is a literal ``str.replace`` of the
   *prefix* only, so ``/v1/schemas/foo/versions`` becomes
   ``/v1/subjects/foo/versions`` deterministically.
3. **Per-target ``httpx.AsyncClient``.** Clients are built once at
   startup, stored on ``app.state.proxy_clients``, and closed on
   shutdown. Timeouts are conservative (30 s total, 5 s connect).
4. **Tenant claim propagation.** The gateway will (in the auth pass
   later in Phase A) verify the OIDC bearer and derive the tenant.
   Until that lands, this router forwards the incoming
   ``X-CF-Principal`` and ``Authorization`` headers verbatim and adds
   an ``X-CF-Forwarded-By: control-plane-api`` breadcrumb so audit
   trails on the satellite can trace the hop.
5. **Hop-by-hop headers are stripped** per RFC 7230 §6.1
   (``Connection``, ``Transfer-Encoding``, ``Host``, etc.) so the
   satellite's response frames the way its own ASGI server would.
6. **Missing target = clean 503.** If a row's ``upstream_url`` is
   ``None`` (satellite not deployed), the route still exists and
   returns a ``ProblemDetail`` 503 with a stable ``code`` so the
   console can degrade gracefully.
7. **OpenAPI stubs.** Each proxied prefix registers a catch-all
   operation on the gateway's OpenAPI so a generated SDK sees the
   route even though the real schema lives on the satellite.

The router registers ``{prefix}/{path:path}`` for every method in
:data:`_METHODS` so a single row proxies GET/POST/PUT/PATCH/DELETE.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from cf_http import ProblemDetail
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from control_plane_api.settings import Settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Route table
# ---------------------------------------------------------------------------


_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")

# Hop-by-hop headers per RFC 7230 §6.1. Stripped on both request and
# response so the downstream connection semantics don't leak. ``Host``
# is added by the httpx client automatically.
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",  # re-computed by httpx / the client
    }
)


@dataclass(frozen=True, slots=True)
class ProxyRoute:
    """One row of the proxy table.

    ``settings_attr`` names the field on :class:`Settings` holding the
    upstream base URL. Resolved at app-build time so
    ``get_settings().dlq_replay_url`` -> the actual URL.

    ``local_prefix`` is what the SPA hits (matched with a
    catch-all ``{path:path}`` suffix).

    ``upstream_prefix`` is what we substitute into the request path
    before forwarding. Most rows leave it identical to
    ``local_prefix``; the schemas/subscriptions/dlp rows override it.

    ``tags`` is used only for OpenAPI grouping.
    """

    local_prefix: str
    upstream_prefix: str
    settings_attr: str
    tags: tuple[str, ...] = field(default_factory=tuple)


# The five satellite services that back Web_page.md. Order matters only
# insofar as more-specific prefixes must be registered before less-
# specific ones (FastAPI matches routes in insertion order).
_ROUTES: tuple[ProxyRoute, ...] = (
    ProxyRoute(
        local_prefix="/v1/dlq",
        upstream_prefix="/v1/dlq",
        settings_attr="dlq_replay_url",
        tags=("dlq",),
    ),
    ProxyRoute(
        local_prefix="/v1/approvals",
        upstream_prefix="/v1/approvals",
        settings_attr="approvals_url",
        tags=("approvals",),
    ),
    # Console UI reads ``/v1/schemas/*``; schema-registry-proxy exposes
    # the Confluent-shaped ``/v1/subjects/*``. Prefix substitution is
    # done in :func:`_rewrite_path`.
    ProxyRoute(
        local_prefix="/v1/schemas",
        upstream_prefix="/v1/subjects",
        settings_attr="schema_proxy_url",
        tags=("schemas",),
    ),
    # ``northbound-webhooks`` publishes under ``/v1/webhooks/subscriptions``;
    # the console-friendly alias is ``/v1/subscriptions``.
    ProxyRoute(
        local_prefix="/v1/subscriptions",
        upstream_prefix="/v1/webhooks/subscriptions",
        settings_attr="webhooks_url",
        tags=("subscriptions",),
    ),
    # ``dlp`` service exposes ``POST /v1/scan``. The console groups it
    # under ``/v1/dlp/scan`` for discoverability.
    ProxyRoute(
        local_prefix="/v1/dlp/scan",
        upstream_prefix="/v1/scan",
        settings_attr="dlp_url",
        tags=("dlp",),
    ),
)


# ---------------------------------------------------------------------------
# Client factory / lifecycle
# ---------------------------------------------------------------------------


def _build_client(base_url: str) -> httpx.AsyncClient:
    """Build a single ``httpx.AsyncClient`` bound to a satellite base URL.

    Timeouts are deliberate:

    * connect = 5 s (satellite is on the same network / mesh).
    * total = 30 s (aligns with the northbound-rest dispatch SLA).

    HTTP/2 is left off — every satellite serves HTTP/1.1 today and
    forcing HTTP/2 would need TLS in dev. Cheap to flip on later.
    """

    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        timeout=httpx.Timeout(30.0, connect=5.0),
        follow_redirects=False,
    )


def build_proxy_clients(settings: Settings) -> dict[str, httpx.AsyncClient]:
    """Return a ``{settings_attr: client}`` map for every configured target.

    Rows whose upstream URL is ``None`` are absent from the map so a
    quick membership check in the forwarder yields the 503 branch.
    """

    out: dict[str, httpx.AsyncClient] = {}
    for row in _ROUTES:
        url = getattr(settings, row.settings_attr, None)
        if url:
            out[row.settings_attr] = _build_client(url)
    # northbound-rest isn't a generic proxy route (it has bespoke
    # connector-lifecycle + register-on-create hooks in
    # ``routers/connectors.py``), but those hooks reuse this same client
    # pool keyed by ``northbound_rest_url``. Build it here so the hooks
    # can actually reach the runtime plane; cleanup is handled by
    # ``close_proxy_clients`` which closes every entry.
    if settings.northbound_rest_url:
        out["northbound_rest_url"] = _build_client(settings.northbound_rest_url)
    return out


async def close_proxy_clients(app: FastAPI) -> None:
    """Close every proxy client on shutdown."""

    clients: dict[str, httpx.AsyncClient] = getattr(
        app.state, "proxy_clients", {}
    ) or {}
    for name, client in list(clients.items()):
        try:
            await client.aclose()
        except Exception:  # pragma: no cover - defensive
            logger.exception("failed to close proxy client %s", name)


# ---------------------------------------------------------------------------
# Request/response plumbing
# ---------------------------------------------------------------------------


def _rewrite_path(local_path: str, route: ProxyRoute) -> str:
    """Map a request path from the local surface to the upstream surface.

    ``local_path`` is the full request path (e.g. ``/v1/schemas/orders/versions``).
    We replace *only* the prefix, once, at the start of the string.
    """

    if not local_path.startswith(route.local_prefix):
        # Defensive: FastAPI wouldn't have routed us here otherwise.
        return local_path
    remainder = local_path[len(route.local_prefix) :]
    return f"{route.upstream_prefix}{remainder}"


def _forward_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    """Strip hop-by-hop headers from an incoming request or upstream response."""

    return {
        k: v
        for k, v in headers.items()
        if k.lower() not in _HOP_BY_HOP
    }


def _unavailable(route: ProxyRoute) -> JSONResponse:
    """503 response used when a route's upstream is not configured."""

    problem = ProblemDetail(
        title="Service Unavailable",
        detail=(
            f"Upstream for {route.local_prefix!r} is not configured "
            f"(set CF_CONTROL_{route.settings_attr.upper()})."
        ),
        code="upstream_not_configured",
        extra={"local_prefix": route.local_prefix},
    )
    return JSONResponse(
        status_code=503,
        content=problem.model_dump(mode="json"),
    )


async def _forward(
    request: Request,
    route: ProxyRoute,
) -> Response:
    """Actually forward a request to the satellite and stream the response back.

    The response body is streamed (``aiter_raw``) so a large DLQ
    listing or a schema-registry versions dump doesn't fully buffer in
    the gateway. The upstream client lifetime is longer than the
    stream, and ``StreamingResponse`` awaits ``aclose()`` on the raw
    stream when the client disconnects.
    """

    clients: dict[str, httpx.AsyncClient] = request.app.state.proxy_clients
    client = clients.get(route.settings_attr)
    if client is None:
        return _unavailable(route)

    target_path = _rewrite_path(request.url.path, route)
    # Preserve the query string as-is (already URL-encoded by Starlette).
    if request.url.query:
        target_path = f"{target_path}?{request.url.query}"

    headers = _forward_headers(dict(request.headers))
    # Breadcrumb so the satellite audit can distinguish gateway-forwarded
    # traffic from direct callers. Non-standard header, prefixed
    # ``X-CF-`` per the framework's internal-header convention.
    headers.setdefault("x-cf-forwarded-by", "control-plane-api")

    body = await request.body()

    # ``send`` + ``build_request`` gives us access to the streaming
    # body of the upstream response without pre-buffering.
    upstream_req = client.build_request(
        method=request.method,
        url=target_path,
        headers=headers,
        content=body if body else None,
    )
    try:
        upstream_resp = await client.send(upstream_req, stream=True)
    except httpx.ConnectError as exc:
        return JSONResponse(
            status_code=502,
            content=ProblemDetail(
                title="Bad Gateway",
                detail=f"Cannot reach upstream for {route.local_prefix!r}: {exc}",
                code="upstream_connect_error",
            ).model_dump(mode="json"),
        )
    except httpx.TimeoutException:
        return JSONResponse(
            status_code=504,
            content=ProblemDetail(
                title="Gateway Timeout",
                detail=f"Upstream for {route.local_prefix!r} timed out.",
                code="upstream_timeout",
            ).model_dump(mode="json"),
        )

    async def _iter() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_resp.aiter_raw():
                yield chunk
        finally:
            await upstream_resp.aclose()

    resp_headers = _forward_headers(upstream_resp.headers)
    return StreamingResponse(
        _iter(),
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=upstream_resp.headers.get("content-type"),
    )


# ---------------------------------------------------------------------------
# Router assembly
# ---------------------------------------------------------------------------


def _openapi_stub(route: ProxyRoute, method: str) -> dict[str, Any]:
    """OpenAPI operation object for a proxied catch-all route.

    We deliberately advertise ``application/json`` bodies and a
    ``ProblemDetail`` error branch so generated clients see something
    consumable; the concrete schemas live on the satellite service and
    are not federated here (Phase A trade-off; the plan explicitly
    parks in-process mounting for Phase D).
    """

    return {
        "summary": f"{method} {route.local_prefix} (proxied to {route.settings_attr})",
        "description": (
            "Reverse-proxied to a satellite service. The concrete "
            "request/response schema is documented on the upstream "
            "service's own OpenAPI; the console consumes both through "
            "this gateway."
        ),
        "tags": list(route.tags) or ["proxy"],
        "responses": {
            "default": {
                "description": "Proxied response from the upstream satellite.",
            },
            "503": {
                "description": (
                    "Upstream not configured. Body is a ProblemDetail "
                    "with code ``upstream_not_configured``."
                ),
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ProblemDetail"}
                    }
                },
            },
        },
    }


def build_proxy_router() -> APIRouter:
    """Return a fresh ``APIRouter`` carrying every proxy route.

    Called once at :func:`create_app` time.
    """

    router = APIRouter(tags=["proxy"])

    for route in _ROUTES:
        # A closure per row so ``route`` is captured by value.
        def _factory(route: ProxyRoute = route):
            async def _handler(request: Request, path: str = "") -> Response:
                return await _forward(request, route)

            _handler.__name__ = f"proxy_{route.settings_attr}"
            return _handler

        handler = _factory()
        for method in _METHODS:
            router.add_api_route(
                # Trailing ``{path:path}`` captures every sub-path including
                # empty (bare-prefix) requests.
                f"{route.local_prefix}/{{path:path}}",
                handler,
                methods=[method],
                # Suppress FastAPI's response validation — we stream the
                # upstream body verbatim.
                response_model=None,
                openapi_extra=_openapi_stub(route, method),
                # Each row registers 5 methods; give them stable operation
                # ids so the OpenAPI diff is meaningful.
                operation_id=f"proxy_{route.settings_attr}_{method.lower()}",
            )
            # Also register the bare-prefix (no trailing slash) form so
            # ``GET /v1/dlq`` (list) works, not just ``/v1/dlq/``.
            router.add_api_route(
                route.local_prefix,
                handler,
                methods=[method],
                response_model=None,
                openapi_extra=_openapi_stub(route, method),
                operation_id=f"proxy_{route.settings_attr}_root_{method.lower()}",
                include_in_schema=False,  # avoid duplicate operation ids in the spec
            )
            # AIP-136 custom-method form ``{prefix}:{action}[/sub]``.
            # Registered so Phase B endpoints like ``POST /v1/dlq:replay``
            # and ``GET /v1/dlq:replay/events`` reach the satellite
            # without breaking the existing ``/v1/dlq/{path:path}``
            # catch-all (which requires a leading slash after the prefix).
            router.add_api_route(
                f"{route.local_prefix}:{{action}}",
                handler,
                methods=[method],
                response_model=None,
                openapi_extra=_openapi_stub(route, method),
                operation_id=(
                    f"proxy_{route.settings_attr}_custom_{method.lower()}"
                ),
                include_in_schema=False,
            )
            router.add_api_route(
                f"{route.local_prefix}:{{action}}/{{path:path}}",
                handler,
                methods=[method],
                response_model=None,
                openapi_extra=_openapi_stub(route, method),
                operation_id=(
                    f"proxy_{route.settings_attr}_custom_sub_{method.lower()}"
                ),
                include_in_schema=False,
            )

    return router


__all__ = [
    "ProxyRoute",
    "build_proxy_clients",
    "build_proxy_router",
    "close_proxy_clients",
]

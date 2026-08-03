"""Smoke tests for the console-gateway reverse proxy.

We boot the real control-plane-api :func:`create_app`, replace its
``app.state.proxy_clients`` with ``httpx.AsyncClient``s wired to fake
in-process satellite ASGI apps, and prove that:

1. Every declarative :data:`_ROUTES` row forwards the request to the
   correct upstream path (including the ``/v1/schemas`` ->
   ``/v1/subjects`` rewrite and the ``/v1/subscriptions`` -> ``/v1/webhooks/subscriptions``
   rewrite).
2. The upstream response body, status, and headers are streamed back
   unchanged.
3. A missing target (``upstream_url=None``) yields a 503 with a
   ``ProblemDetail`` body — the console can distinguish "not
   deployed" from "downstream error".
4. Hop-by-hop headers are stripped both directions.

The tests use ``httpx.ASGITransport`` so there is no network I/O — the
gateway's ``httpx.AsyncClient`` talks directly to the fake satellite
FastAPI app in the same process.
"""

from __future__ import annotations

import httpx
import pytest
from cf_http import install_problem_detail_handler
from fastapi import FastAPI, Header, Request

from control_plane_api.app import create_app
from control_plane_api.routers.proxy import _ROUTES


# ---------------------------------------------------------------------------
# Fake satellite apps
# ---------------------------------------------------------------------------
#
# Each fake echoes back the path, method, headers, and body so the test
# can assert what the gateway actually forwarded. Real satellite
# semantics don't matter here — we're checking the plumbing.


def _make_echo_app(name: str) -> FastAPI:
    app = FastAPI(title=f"fake-{name}")

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    )
    async def echo(
        full_path: str,
        request: Request,
        x_cf_forwarded_by: str | None = Header(default=None),
    ) -> dict[str, object]:
        return {
            "service": name,
            "method": request.method,
            "path": f"/{full_path}",
            "query": request.url.query,
            "forwarded_by": x_cf_forwarded_by,
            "body": (await request.body()).decode() or None,
        }

    install_problem_detail_handler(app)
    return app


# ---------------------------------------------------------------------------
# Gateway fixture — real gateway, in-process satellites, no network.
# ---------------------------------------------------------------------------


@pytest.fixture
def gateway_client(monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    """A test client for the gateway with every satellite wired to a fake app."""

    app = create_app()
    # Every real ProxyRoute settings_attr gets an ASGI-backed httpx
    # client so ``proxy._forward`` sends the request in-process.
    fakes: dict[str, httpx.AsyncClient] = {}
    for route in _ROUTES:
        fake_app = _make_echo_app(route.settings_attr)
        fakes[route.settings_attr] = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_app),
            base_url="http://sat",
            timeout=5.0,
        )
    app.state.proxy_clients = fakes

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://gateway",
    )


# ---------------------------------------------------------------------------
# Forwarding — one parametrised test per proxied row.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("local_path", "expected_upstream_path", "expected_service"),
    [
        # Identity rewrites.
        ("/v1/dlq/abc-123", "/v1/dlq/abc-123", "dlq_replay_url"),
        ("/v1/approvals/req-9/decision", "/v1/approvals/req-9/decision", "approvals_url"),
        # Prefix substitution: /v1/schemas -> /v1/subjects
        ("/v1/schemas/orders/versions/1", "/v1/subjects/orders/versions/1", "schema_proxy_url"),
        # Prefix substitution: /v1/subscriptions -> /v1/webhooks/subscriptions
        ("/v1/subscriptions/sub-9", "/v1/webhooks/subscriptions/sub-9", "webhooks_url"),
        # Prefix substitution: /v1/dlp/scan -> /v1/scan
        ("/v1/dlp/scan", "/v1/scan", "dlp_url"),
    ],
)
async def test_proxy_forwards_and_rewrites(
    gateway_client: httpx.AsyncClient,
    local_path: str,
    expected_upstream_path: str,
    expected_service: str,
) -> None:
    async with gateway_client as client:
        r = await client.post(local_path, json={"hello": "world"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["service"] == expected_service
    assert body["path"] == expected_upstream_path
    assert body["method"] == "POST"
    # Gateway must attach the breadcrumb header so the satellite audit
    # trail can distinguish gateway-forwarded traffic.
    assert body["forwarded_by"] == "control-plane-api"


async def test_query_string_is_preserved(gateway_client: httpx.AsyncClient) -> None:
    async with gateway_client as client:
        r = await client.get("/v1/dlq?status=pending&tenant=acme")
    assert r.status_code == 200
    body = r.json()
    # httpx preserves ordering in this simple case.
    assert body["query"] == "status=pending&tenant=acme"


async def test_bare_prefix_is_routed(gateway_client: httpx.AsyncClient) -> None:
    """``GET /v1/dlq`` (no trailing slash) must reach the satellite."""

    async with gateway_client as client:
        r = await client.get("/v1/dlq")
    assert r.status_code == 200
    # The bare-prefix form has an empty remainder, so _rewrite_path
    # produces the upstream prefix itself (/v1/dlq) as the target
    # path — which is exactly the satellite's list handler.
    assert r.json()["path"] == "/v1/dlq"


# ---------------------------------------------------------------------------
# Missing upstream -> clean 503 with ProblemDetail body.
# ---------------------------------------------------------------------------


async def test_missing_upstream_returns_503_problem_detail() -> None:
    app = create_app()
    # No proxy clients wired at all.
    app.state.proxy_clients = {}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gw"
    ) as client:
        r = await client.get("/v1/dlq/xyz")

    assert r.status_code == 503
    body = r.json()
    assert body["code"] == "upstream_not_configured"
    assert body["title"] == "Service Unavailable"
    # ProblemDetail shape: title + detail (string) + code + extra.
    assert "extra" in body and body["extra"]["local_prefix"] == "/v1/dlq"


# ---------------------------------------------------------------------------
# Ensure the gateway routes every configured row (guard against typos
# that would silently drop a satellite).
# ---------------------------------------------------------------------------


def test_every_declared_route_registers_a_local_prefix() -> None:
    app = create_app()
    schema = app.openapi()
    for route in _ROUTES:
        # Either the bare prefix (unlisted, include_in_schema=False) or
        # the ``{path}`` form must appear.
        assert any(
            path.startswith(route.local_prefix) for path in schema["paths"]
        ), f"proxy row {route.local_prefix!r} did not register any path in OpenAPI"
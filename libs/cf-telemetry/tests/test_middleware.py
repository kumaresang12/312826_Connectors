"""Smoke test that `install_asgi_middleware` records metrics for a FastAPI app."""

from __future__ import annotations

import pytest
from cf_telemetry import REQUESTS, install_asgi_middleware
from cf_telemetry.tracing import _reset_for_tests
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.fixture(autouse=True)
def _fresh_tracing() -> None:
    _reset_for_tests()


@pytest.mark.asyncio
async def test_middleware_wraps_requests_and_bumps_counters() -> None:
    app = FastAPI()

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    install_asgi_middleware(app, service_name="cf-test")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        resp = await ac.get("/ping")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

    # REQUESTS is a Noop counter when prometheus-client isn't installed;
    # in that case there's nothing to introspect. When installed, we can
    # check the labelled counter went up.
    from cf_telemetry.metrics import _prom  # type: ignore[attr-defined]

    if _prom is not None:  # pragma: no branch - trivial
        labelled = REQUESTS.labels("cf-test", "GET", "/ping", "200")
        # `_value.get()` is the internal API for the Prometheus python client.
        assert labelled._value.get() >= 1

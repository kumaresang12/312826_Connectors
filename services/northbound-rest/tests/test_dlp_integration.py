"""Phase 12: inline DLP on northbound-rest response bodies.

The Phase 12 exit criterion says: "a PII-classified record cannot
leave the platform without a redaction pass". We prove that by
wiring the DLP middleware into the northbound-rest app and asserting
the ``GET /v1/runs/{run_id}`` response is redacted / refused when
its body contains PII / PHI.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cf_dlp import PROFILE_PERMISSIVE, PROFILE_STRICT, DlpProfile, RegexScanner
from northbound_rest import (
    Dispatcher,
    InMemoryConnectionResolver,
    InMemoryRunRegistry,
    RunView,
    create_app,
)
from northbound_rest.registry import RunRegistry, utcnow


def _profile_for(tenant: str | None) -> DlpProfile:
    if tenant == "dev":
        return PROFILE_PERMISSIVE
    return PROFILE_STRICT


@pytest_asyncio.fixture
async def dlp_client() -> AsyncIterator[tuple[AsyncClient, RunRegistry]]:
    registry = InMemoryRunRegistry()
    resolver = InMemoryConnectionResolver()

    dispatcher = Dispatcher(
        resolver=resolver, scheduler=None, registry=registry  # type: ignore[arg-type]
    )
    app: FastAPI = create_app(
        dispatcher=dispatcher,
        registry=registry,
        dlp_scanner=RegexScanner(),
        dlp_profile_for=_profile_for,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c, registry


async def _seed(
    registry: RunRegistry, *, run_id: str, error: str | None = None
) -> None:
    await registry.register(
        RunView(
            run_id=run_id,
            tenant="acme",
            connection_id="conn-shopify-1",
            capability="orders.upsert",
            idempotency_key=f"idem-{run_id}",
            status="succeeded" if error is None else "failed",
            error_message=error,
            created_at=utcnow(),
            finished_at=utcnow(),
        )
    )


@pytest.mark.asyncio
async def test_clean_run_passes_through(
    dlp_client: tuple[AsyncClient, RunRegistry],
) -> None:
    client, registry = dlp_client
    await _seed(registry, run_id="run-clean")
    r = await client.get("/v1/runs/run-clean")
    assert r.status_code == 200
    body = r.json()
    assert body["run_id"] == "run-clean"


@pytest.mark.asyncio
async def test_pii_bearing_error_is_redacted(
    dlp_client: tuple[AsyncClient, RunRegistry],
) -> None:
    client, registry = dlp_client
    await _seed(
        registry,
        run_id="run-pii",
        error="failed to notify jane@example.com",
    )
    r = await client.get("/v1/runs/run-pii")
    assert r.status_code == 200
    body = r.json()
    assert "jane@example.com" not in body["error_message"]
    assert "[EMAIL]" in body["error_message"]


@pytest.mark.asyncio
async def test_phi_bearing_error_is_refused(
    dlp_client: tuple[AsyncClient, RunRegistry],
) -> None:
    client, registry = dlp_client
    await _seed(
        registry,
        run_id="run-phi",
        error="patient record MRN: 1234567 could not be located",
    )
    r = await client.get("/v1/runs/run-phi")
    assert r.status_code == 403
    body = r.json()
    assert body["detail"] == "response refused by DLP policy"
    assert "phi" in body["dlp_reason"]


@pytest.mark.asyncio
async def test_permissive_tenant_gets_redaction_not_refusal(
    dlp_client: tuple[AsyncClient, RunRegistry],
) -> None:
    client, registry = dlp_client
    await _seed(
        registry,
        run_id="run-phi-dev",
        error="patient record MRN: 1234567 could not be located",
    )
    r = await client.get(
        "/v1/runs/run-phi-dev", headers={"X-CF-Tenant": "dev"}
    )
    # Permissive: even PHI redacts rather than refuses.
    assert r.status_code == 200
    body = r.json()
    assert "1234567" not in body["error_message"]

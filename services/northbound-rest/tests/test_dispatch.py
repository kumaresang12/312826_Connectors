"""End-to-end tests for the action dispatch route."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from runtime_worker import InMemoryBus
from scheduler.service import SchedulerService

from northbound_rest import (
    Dispatcher,
    InMemoryConnectionResolver,
    InMemoryRunRegistry,
    create_app,
)

pytestmark = pytest.mark.asyncio


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["service"] == "northbound-rest"


async def test_dispatch_happy_path(client: AsyncClient, bus: InMemoryBus) -> None:
    resp = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "abc-123", "X-CF-Principal": "user:alice"},
        json={"input": {"limit": 25}},
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "pending"
    assert body["capability"] == "list_orders"
    assert body["connection_id"] == "conn-shopify-1"
    assert body["tenant"] == "acme"
    assert body["idempotency_key"] == "abc-123"
    assert body["run_id"].startswith("run-")

    # And the runtime bus actually saw the envelope.
    assert bus._requests.qsize() == 1  # type: ignore[attr-defined]


async def test_dispatch_carries_the_caller_principal(client: AsyncClient, bus: InMemoryBus) -> None:
    """The runtime plane must be able to name who asked for a run.

    Without this the approvals path and the audit trail can only report a
    synthetic ``system:`` principal.
    """
    await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "who-asked", "X-CF-Principal": "user:alice"},
        json={"input": {}},
    )
    request = bus._requests.get_nowait()  # type: ignore[attr-defined]
    assert request.principal == "user:alice"


async def test_dispatch_without_a_principal_header_records_anonymous(
    client: AsyncClient, bus: InMemoryBus
) -> None:
    """An unidentified caller is recorded as such, not left blank."""
    await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "no-principal"},
        json={"input": {}},
    )
    request = bus._requests.get_nowait()  # type: ignore[attr-defined]
    assert request.principal == "anonymous"


async def test_missing_idempotency_key_returns_problem_400(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        json={"input": {}},
    )
    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == "idempotency_key_required"
    assert body["title"] == "Missing Idempotency-Key"


async def test_unknown_connection_returns_problem_404(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/connections/does-not-exist/actions/list_orders",
        headers={"Idempotency-Key": "abc-123"},
        json={"input": {}},
    )
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/problem+json")
    body = resp.json()
    assert body["code"] == "connection_not_found"


async def test_invalid_capability_returns_422(client: AsyncClient) -> None:
    # Capability slug fails the path regex — FastAPI returns 422.
    resp = await client.post(
        "/v1/connections/conn-shopify-1/actions/BadCap!",
        headers={"Idempotency-Key": "abc-123"},
        json={"input": {}},
    )
    assert resp.status_code == 422


async def test_replay_returns_same_run_id(client: AsyncClient, bus: InMemoryBus) -> None:
    first = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "replay-key", "X-CF-Principal": "user:alice"},
        json={"input": {"limit": 10}},
    )
    assert first.status_code == 202

    second = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "replay-key", "X-CF-Principal": "user:alice"},
        # Different body — replay MUST NOT re-execute.
        json={"input": {"limit": 999}},
    )
    assert second.status_code == 202
    assert second.json()["run_id"] == first.json()["run_id"]

    # Only ONE envelope should have hit the runtime bus.
    assert bus._requests.qsize() == 1  # type: ignore[attr-defined]


async def test_different_key_gets_new_run(client: AsyncClient, bus: InMemoryBus) -> None:
    first = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "key-a"},
        json={"input": {}},
    )
    second = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "key-b"},
        json={"input": {}},
    )
    assert first.json()["run_id"] != second.json()["run_id"]
    assert bus._requests.qsize() == 2  # type: ignore[attr-defined]


async def test_rate_limited_returns_problem_429_with_retry_after() -> None:
    bus = InMemoryBus()
    resolver = InMemoryConnectionResolver()
    from northbound_rest import ResolvedConnection

    resolver.register(
        "conn-1",
        ResolvedConnection(
            tenant="acme",
            connector="shopify",
            connector_version="1.0.0",
            config_values={},
            secret_refs={},
        ),
    )
    registry = InMemoryRunRegistry()

    async def accept(req: object) -> None:
        # The scheduler enforces the bucket BEFORE calling accept; keep
        # the sink cheap.
        await bus.submit(req)  # type: ignore[arg-type]

    # 1-token bucket, slow refill — second submit within the window
    # must be rate-limited.
    scheduler = SchedulerService(accept=accept, capacity=1.0, refill_rate=0.5)
    dispatcher = Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)
    app = create_app(dispatcher=dispatcher, registry=registry)

    from httpx import ASGITransport

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        ok = await client.post(
            "/v1/connections/conn-1/actions/list_orders",
            headers={"Idempotency-Key": "k1"},
            json={"input": {}},
        )
        assert ok.status_code == 202

        rate_limited = await client.post(
            "/v1/connections/conn-1/actions/list_orders",
            headers={"Idempotency-Key": "k2"},
            json={"input": {}},
        )
        assert rate_limited.status_code == 429
        assert rate_limited.headers["content-type"].startswith("application/problem+json")
        assert "Retry-After" in rate_limited.headers
        body = rate_limited.json()
        assert body["code"] == "rate_limited"
        assert body["extra"]["retry_after_seconds"] > 0

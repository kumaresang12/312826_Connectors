"""HTTP contract for the internal publish endpoint."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from northbound_events import InMemoryEventBus, InMemorySeenStore

pytestmark = pytest.mark.asyncio


def _envelope_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "stripe",
        "capability": "charges.list",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC).isoformat(),
        "payload": {"amount": 4200},
    }
    body.update(overrides)
    return body


async def test_health_reports_bus_and_open_state(client: AsyncClient) -> None:
    r = await client.get("/v1/events/health")
    assert r.status_code == 200
    data = r.json()
    assert data["bus"] == "InMemoryEventBus"
    assert data["open"] is True


async def test_publish_accepts_envelope_and_fans_out(
    client: AsyncClient, bus: InMemoryEventBus
) -> None:
    r = await client.post("/v1/events/publish", json=_envelope_body())
    assert r.status_code == 202
    data = r.json()
    assert data["status"] == "accepted"
    assert data["duplicate"] is False
    # Bus must have observed the publish.
    assert len(bus.published) == 1
    published = bus.published[0]
    assert published.tenant_id == "acme"
    assert published.connection_id == "conn-1"
    assert published.payload == {"amount": 4200}


async def test_publish_is_idempotent_under_repeated_header(
    client: AsyncClient, bus: InMemoryEventBus
) -> None:
    """Same Idempotency-Key twice: second call is a duplicate no-op."""
    headers = {"Idempotency-Key": "op-42"}
    r1 = await client.post(
        "/v1/events/publish", json=_envelope_body(), headers=headers
    )
    r2 = await client.post(
        "/v1/events/publish", json=_envelope_body(), headers=headers
    )
    assert r1.status_code == 202
    # 202 on the accepted path; the duplicate path still returns 202
    # because we set that as the endpoint's default status code —
    # FastAPI only overrides it on error. What matters is the body's
    # ``duplicate`` flag and that only one publish reached the bus.
    assert r1.json()["duplicate"] is False
    assert r2.json()["duplicate"] is True
    assert len(bus.published) == 1


async def test_publish_key_in_body_also_dedupes(
    client: AsyncClient, bus: InMemoryEventBus
) -> None:
    """When no header is provided, the envelope's own key deduplicates."""
    body = _envelope_body(idempotency_key="body-key-1")
    r1 = await client.post("/v1/events/publish", json=body)
    r2 = await client.post("/v1/events/publish", json=body)
    assert r1.json()["duplicate"] is False
    assert r2.json()["duplicate"] is True
    assert len(bus.published) == 1


async def test_publish_rejects_malformed_envelope(client: AsyncClient) -> None:
    """Bad tenant pattern must yield a 422, not a 500."""
    body = _envelope_body(tenant_id="INVALID CAPS")
    r = await client.post("/v1/events/publish", json=body)
    assert r.status_code == 422


async def test_publish_returns_503_when_bus_is_closed(
    client: AsyncClient, bus: InMemoryEventBus
) -> None:
    await bus.close()
    r = await client.post("/v1/events/publish", json=_envelope_body())
    assert r.status_code == 503


async def test_header_key_overrides_body_key(
    client: AsyncClient,
    bus: InMemoryEventBus,
    seen: InMemorySeenStore,
) -> None:
    """Header wins over the body key for dedup lookup."""
    # First call: header key ``H1`` recorded.
    await client.post(
        "/v1/events/publish",
        json=_envelope_body(idempotency_key="B1"),
        headers={"Idempotency-Key": "H1"},
    )
    # Second call: different body key but SAME header key → duplicate.
    r2 = await client.post(
        "/v1/events/publish",
        json=_envelope_body(idempotency_key="B2"),
        headers={"Idempotency-Key": "H1"},
    )
    assert r2.json()["duplicate"] is True
    # And ``H1`` — not ``B1`` — is what got remembered.
    assert await seen.seen("H1")
    assert not await seen.seen("B1")

"""Shared fixtures for northbound-webhooks tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from cf_core.events import EventEnvelope
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from northbound_webhooks import (
    InMemoryDeadLetterSink,
    InMemorySubscriptionStore,
    Settings,
    Subscription,
    create_app,
)


@pytest.fixture
def store() -> InMemorySubscriptionStore:
    return InMemorySubscriptionStore()


@pytest.fixture
def dead_letter() -> InMemoryDeadLetterSink:
    return InMemoryDeadLetterSink(capacity=100)


@pytest.fixture
def settings() -> Settings:
    # Short backoff + tight retry budget so tests finish in ms.
    return Settings(
        max_attempts=3,
        backoff_base_seconds=0.001,
        backoff_max_seconds=0.01,
        request_timeout_seconds=1.0,
        dead_letter_capacity=100,
    )


@pytest.fixture
def app(
    settings: Settings,
    store: InMemorySubscriptionStore,
    dead_letter: InMemoryDeadLetterSink,
) -> FastAPI:
    return create_app(settings=settings, store=store, dead_letter=dead_letter)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest.fixture
def sample_envelope() -> EventEnvelope:
    return EventEnvelope(
        tenant_id="acme",
        connection_id="conn-1",
        connector="shopify",
        capability="orders.list",
        occurred_at=datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC),
        sequence=1,
        payload={"order_id": "O-1"},
        trace_id="trace-1",
        idempotency_key="idem-1",
    )


@pytest.fixture
def sample_subscription() -> Subscription:
    return Subscription(
        tenant_id="acme",
        url="https://example.test/hook",  # type: ignore[arg-type]
        connector="shopify",
        capability=None,
        secret="s" * 40,  # >= 32 chars
    )

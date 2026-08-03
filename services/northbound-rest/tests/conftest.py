"""Shared fixtures for northbound-rest tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from runtime_worker import InMemoryBus, RunRequest
from scheduler.service import SchedulerService

from northbound_rest import (
    Dispatcher,
    InMemoryConnectionResolver,
    InMemoryRunRegistry,
    ResolvedConnection,
    create_app,
)


@pytest.fixture
def bus() -> InMemoryBus:
    return InMemoryBus()


@pytest.fixture
def resolver() -> InMemoryConnectionResolver:
    r = InMemoryConnectionResolver()
    r.register(
        "conn-shopify-1",
        ResolvedConnection(
            tenant="acme",
            connector="shopify",
            connector_version="1.2.3",
            config_values={"shop": "acme.myshopify.com"},
            secret_refs={"api_key": "vault:kv/data/tenants/acme/connectors/shopify/conn-1#api_key"},
        ),
    )
    return r


@pytest.fixture
def registry() -> InMemoryRunRegistry:
    return InMemoryRunRegistry()


@pytest.fixture
def scheduler(bus: InMemoryBus) -> SchedulerService:
    async def accept(req: RunRequest) -> None:
        await bus.submit(req)

    # Generous defaults for happy-path tests; the rate-limit test builds
    # its own scheduler with a 1-token bucket.
    return SchedulerService(accept=accept, capacity=100.0, refill_rate=100.0)


@pytest.fixture
def dispatcher(
    resolver: InMemoryConnectionResolver,
    scheduler: SchedulerService,
    registry: InMemoryRunRegistry,
) -> Dispatcher:
    return Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)


@pytest.fixture
def app(dispatcher: Dispatcher, registry: InMemoryRunRegistry) -> FastAPI:
    return create_app(dispatcher=dispatcher, registry=registry)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

"""Shared fixtures for northbound-mcp tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from northbound_mcp import (
    ExposedCapability,
    InMemoryDispatcher,
    Settings,
    ToolCatalog,
    create_app,
)


@pytest.fixture
def catalog() -> ToolCatalog:
    return ToolCatalog(
        entries=(
            ExposedCapability(
                tenant="acme",
                connector="salesforce-orders",
                connector_version="0.1.0",
                capability="list_orders",
                title="List Salesforce orders",
                description="Fetch Salesforce Orders records updated since a cursor.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "since": {"type": "string", "format": "date-time"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["since"],
                },
            ),
            ExposedCapability(
                tenant="acme",
                connector="salesforce-orders",
                connector_version="0.1.0",
                capability="get_order",
                title="Get Salesforce order",
                description="Fetch a single Salesforce order by id.",
                input_schema={"type": "object"},
            ),
            # A different tenant — must NOT leak into acme's tool list.
            ExposedCapability(
                tenant="beta",
                connector="postgres-cdc",
                connector_version="0.1.0",
                capability="stream_changes",
                title="Stream Postgres changes",
                description="CDC stream from a Postgres source.",
                input_schema={"type": "object"},
            ),
        )
    )


@pytest.fixture
def dispatcher() -> InMemoryDispatcher:
    return InMemoryDispatcher()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def app(
    settings: Settings,
    catalog: ToolCatalog,
    dispatcher: InMemoryDispatcher,
) -> FastAPI:
    return create_app(settings=settings, catalog=catalog, dispatcher=dispatcher)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

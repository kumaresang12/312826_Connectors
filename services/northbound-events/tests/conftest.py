"""Shared fixtures for northbound-events tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from northbound_events import InMemoryEventBus, InMemorySeenStore
from northbound_events.app import create_app


@pytest.fixture
def bus() -> InMemoryEventBus:
    return InMemoryEventBus()


@pytest.fixture
def seen() -> InMemorySeenStore:
    return InMemorySeenStore(capacity=1024)


@pytest.fixture
def app(bus: InMemoryEventBus, seen: InMemorySeenStore) -> FastAPI:
    return create_app(bus=bus, seen=seen)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

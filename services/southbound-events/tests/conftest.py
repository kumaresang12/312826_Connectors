"""Shared fixtures for southbound-events tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from southbound_events import InMemoryEventSource, InMemorySeenStore, Settings
from southbound_events.app import create_app
from southbound_events.sinks import RecordingSink


@pytest.fixture
def settings() -> Settings:
    return Settings(tenant="acme", connection_id="snow-prod")


@pytest.fixture
def source() -> InMemoryEventSource:
    return InMemoryEventSource()


@pytest.fixture
def seen() -> InMemorySeenStore:
    return InMemorySeenStore(capacity=1024)


@pytest.fixture
def sink() -> RecordingSink:
    return RecordingSink()


@pytest.fixture
def app(
    settings: Settings,
    source: InMemoryEventSource,
    seen: InMemorySeenStore,
    sink: RecordingSink,
) -> FastAPI:
    return create_app(settings=settings, source=source, seen=seen, sink=sink)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

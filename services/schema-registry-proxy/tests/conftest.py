"""Shared fixtures for schema-registry-proxy tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from schema_registry_proxy import InMemorySubjectStore, Settings, create_app


@pytest.fixture
def store() -> InMemorySubjectStore:
    return InMemorySubjectStore()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def app(settings: Settings, store: InMemorySubjectStore) -> FastAPI:
    return create_app(settings=settings, store=store)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

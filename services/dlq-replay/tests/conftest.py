"""Shared fixtures for dlq-replay tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from runtime_worker import RunRequest, RunResult

from dlq_replay import (
    DLQEntry,
    InMemoryDLQStore,
    Settings,
    create_app,
    make_entry_id,
)
from dlq_replay.replay import InMemoryEmitter, in_memory_emitter


@pytest.fixture
def store() -> InMemoryDLQStore:
    return InMemoryDLQStore(capacity=100)


@pytest.fixture
def emitter() -> InMemoryEmitter:
    return in_memory_emitter()


@pytest.fixture
def settings() -> Settings:
    return Settings(store_capacity=100)


@pytest.fixture
def app(
    settings: Settings,
    store: InMemoryDLQStore,
    emitter: InMemoryEmitter,
) -> FastAPI:
    return create_app(settings=settings, store=store, emitter=emitter)


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


def make_request(
    *,
    connector: str = "salesforce-orders",
    tenant: str = "acme",
    capability: str = "list_orders",
    run_id: str = "run-1",
    attempt: int = 3,
) -> RunRequest:
    return RunRequest(
        run_id=run_id,
        tenant=tenant,
        connector=connector,
        connector_version="0.1.0",
        capability=capability,
        config_values={"base_url": "https://example.test"},
        secret_refs={},
        input={"since": "2025-01-01"},
        idempotency_key=f"idem-{run_id}",
        trace_id=f"trace-{run_id}",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=attempt,
    )


def make_result(request: RunRequest, *, status: str = "terminal_error") -> RunResult:
    return RunResult(
        run_id=request.run_id,
        tenant=request.tenant,
        connector=request.connector,
        capability=request.capability,
        status=status,
        records=[],
        error_type="TerminalError",
        error_message="poison record: unexpected schema",
        attempts=request.attempt,
    )


@pytest.fixture
def sample_entry() -> DLQEntry:
    req = make_request()
    res = make_result(req)
    return DLQEntry(
        id=make_entry_id(req),
        tenant=req.tenant,
        connector=req.connector,
        capability=req.capability,
        request=req,
        result=res,
    )

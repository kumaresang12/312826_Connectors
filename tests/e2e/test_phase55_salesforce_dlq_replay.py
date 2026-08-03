"""Phase 5.5 end-to-end: Salesforce Orders through the runtime, DLQ, and replay.

Wire path exercised (all in-process):

    RunRequest --submit()-> InMemoryBus --stream()-> Worker
                                                       |
        SalesforceOrdersConnector.execute()  <--drives-|
                     |
                     +--> yields records until it hits a POISON_MARKER, then
                          raises TerminalError
                                                       |
                                       Worker --emit_dlq()-> InMemoryBus.dlq
                                                       |
                              encode_dlq(req, result)  -> dlq-replay ingest
                                                       |
                          dlq-replay app --POST /v1/dlq/{id}/replay-> emitter
                                                       |
                              emitter emits onto cf.runs.salesforce-orders
                                                       |
                     Executor.run_once with a CLEAN HTTP fake succeeds

Every hop is asserted, so if any layer (runtime worker, DLQ wire format,
replay app) drifts the test fails at the right layer.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from cf_sdk import InMemorySecretResolver
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from runtime_worker import (
    Executor,
    InMemoryBus,
    PluginLoader,
    RunRequest,
    Worker,
)
from runtime_worker.kafka import decode_request, encode_dlq

from cf_connector_salesforce_orders import (
    HTTPResponse,
    POISON_MARKER,
    SalesforceOrdersConnector,
)
from dlq_replay import (
    InMemoryDLQStore,
    create_app as create_dlq_app,
    ingest_envelope,
)
from dlq_replay.replay import in_memory_emitter


# ---------------------------------------------------------------------------
# Wiring helpers
# ---------------------------------------------------------------------------


class ScriptedHTTP:
    """Records every call and returns responses off a script.

    The script is an ordered list of ``HTTPResponse`` objects; each call
    pops the next one. If the script runs out we raise so the test fails
    loudly rather than reusing a stale response.
    """

    def __init__(self, responses: list[HTTPResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.calls.append(url)
        if not self._responses:
            raise AssertionError(f"ScriptedHTTP ran out of responses at url={url}")
        return self._responses.pop(0)


def _poison_page() -> HTTPResponse:
    return HTTPResponse(
        status_code=200,
        body={
            "done": True,
            "records": [
                {"Id": "001", "OrderNumber": "SO-1"},
                # Marker triggers TerminalError in the connector, which
                # the runtime routes to the DLQ.
                {"Id": "002", POISON_MARKER: True},
            ],
        },
    )


def _clean_page() -> HTTPResponse:
    return HTTPResponse(
        status_code=200,
        body={
            "done": True,
            "records": [
                {"Id": "001", "OrderNumber": "SO-1"},
                {"Id": "002", "OrderNumber": "SO-2"},
            ],
        },
    )


def _make_request(*, run_id: str = "run-1") -> RunRequest:
    return RunRequest(
        run_id=run_id,
        tenant="acme",
        connector="salesforce-orders",
        connector_version="0.1.0",
        capability="list_orders",
        config_values={
            "base_url": "https://acme.my.salesforce.com",
            "api_version": "v60.0",
        },
        secret_refs={
            "token": "vault://kv/data/tenants/acme/salesforce#token",
        },
        input={"since": "2025-01-01T00:00:00Z", "limit": 100},
        idempotency_key=f"idem-{run_id}",
        trace_id=f"trace-{run_id}",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
    )


def _make_executor() -> Executor:
    resolver = InMemorySecretResolver()
    resolver.register(
        "vault://kv/data/tenants/acme/salesforce#token", "test-token-xyz"
    )
    return Executor(secrets=resolver)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def bus() -> InMemoryBus:
    return InMemoryBus()


@pytest.fixture
def dlq_store() -> InMemoryDLQStore:
    return InMemoryDLQStore(capacity=100)


@pytest.fixture
def emitter():
    return in_memory_emitter()


@pytest.fixture
def dlq_app(dlq_store: InMemoryDLQStore, emitter) -> FastAPI:
    return create_dlq_app(store=dlq_store, emitter=emitter)


@pytest_asyncio.fixture
async def dlq_client(dlq_app: FastAPI):
    transport = ASGITransport(app=dlq_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


async def test_poison_record_flows_to_dlq_and_can_be_replayed(
    bus: InMemoryBus,
    dlq_store: InMemoryDLQStore,
    dlq_client: AsyncClient,
    emitter,
) -> None:
    # ---- Arrange: connector wired with a poison-yielding HTTP fake ----
    poison_http = ScriptedHTTP([_poison_page()])

    # ``PluginLoader.register`` needs a class, but our connector needs a
    # fake HTTP client injected. We stash the fake as a class attribute
    # (test-scoped) and read it from a subclass' ``__init__``.
    class ScriptedConnector(SalesforceOrdersConnector):
        def __init__(self) -> None:
            super().__init__(http=poison_http)

    loader = PluginLoader()
    loader.register("salesforce-orders", ScriptedConnector)
    executor = _make_executor()
    worker = Worker(loader=loader, executor=executor, source=bus, sink=bus)

    # ---- Act 1: submit one request, run the worker until close ----
    request = _make_request()
    await bus.submit(request)
    # Close signals the source to stop after the current queue drains,
    # so run_forever returns cleanly instead of hanging.
    await bus._requests.put(None)  # noqa: SLF001 - direct poison for test
    await worker.run_forever()

    # ---- Assert 1: poison record landed in the DLQ, no result on the ok topic ----
    assert bus.results == [], "poison record must not surface as a successful result"
    assert len(bus.dlq) == 1, "poison record must produce exactly one DLQ entry"
    dlq_req, dlq_res = bus.dlq[0]
    assert dlq_req.run_id == "run-1"
    assert dlq_res.status == "terminal_error"
    assert dlq_res.error_type == "TerminalError"
    assert "poison" in (dlq_res.error_message or "").lower()

    # ---- Act 2: hand the envelope to dlq-replay (same wire format the
    # Kafka backend would deliver) ----
    envelope = encode_dlq(dlq_req, dlq_res)
    entry = await ingest_envelope(dlq_store, envelope)
    assert entry.id == "salesforce-orders:run-1"

    # ---- Assert 2: /v1/dlq surfaces the entry as pending ----
    listing = await dlq_client.get("/v1/dlq")
    assert listing.status_code == 200
    body = listing.json()
    assert len(body) == 1
    assert body[0]["status"] == "pending"

    # ---- Act 3: replay via HTTP ----
    replay_resp = await dlq_client.post(f"/v1/dlq/{entry.id}/replay")
    assert replay_resp.status_code == 200, replay_resp.text
    replay_body = replay_resp.json()
    assert replay_body["replay_count"] == 1

    # ---- Assert 3: emitter published onto cf.runs.salesforce-orders ----
    assert len(emitter.sent) == 1
    sent = emitter.sent[0]
    assert sent.topic == "cf.runs.salesforce-orders"
    headers = dict(sent.headers)
    assert headers["cf-replayed-from"] == entry.id.encode("utf-8")

    # ---- Act 4: re-run the executor with a CLEAN fake to prove the
    # replayed request succeeds on the second attempt ----
    replay_request = decode_request(sent.value)
    # Sanity: same connector/tenant/capability, new run_id, forwarded idempotency.
    assert replay_request.connector == request.connector
    assert replay_request.tenant == request.tenant
    assert replay_request.capability == request.capability
    assert replay_request.idempotency_key == request.idempotency_key
    assert replay_request.run_id != request.run_id

    clean_http = ScriptedHTTP([_clean_page()])
    clean_plugin = SalesforceOrdersConnector(http=clean_http)
    clean_result = await executor.run_once(clean_plugin, replay_request)
    assert clean_result.status == "ok", clean_result.error_message
    assert [r["Id"] for r in clean_result.records] == ["001", "002"]

    # ---- Assert 4: dlq-replay's stats reflect the terminal transition ----
    stats = (await dlq_client.get("/v1/dlq/stats")).json()
    assert stats == {"total": 1, "pending": 0, "replayed": 1, "discarded": 0}

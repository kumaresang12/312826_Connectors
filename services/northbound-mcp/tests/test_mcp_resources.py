"""Phase 8 tests: MCP resources & prompts."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from northbound_mcp import (
    ExposedCapability,
    InMemoryDispatcher,
    InMemoryRunLogStore,
    Settings,
    ToolCatalog,
    create_app,
)
from northbound_mcp.jsonrpc import JSONRPCErrorCode


def _rpc(method: str, params: object | None = None, *, id: int | str = 1) -> dict:
    body: dict[str, object] = {"jsonrpc": "2.0", "method": method, "id": id}
    if params is not None:
        body["params"] = params
    return body


HEADERS = {"X-CF-Tenant": "acme"}


CATALOG = ToolCatalog(
    entries=(
        ExposedCapability(
            tenant="acme",
            connector="salesforce-orders",
            connector_version="0.1.0",
            capability="list_orders",
            title="List Salesforce orders",
            description="Fetch Salesforce Orders updated since a cursor.",
            input_schema={
                "type": "object",
                "properties": {"since": {"type": "string"}},
                "required": ["since"],
            },
        ),
        ExposedCapability(
            tenant="beta",
            connector="postgres-cdc",
            connector_version="0.1.0",
            capability="stream_changes",
            title="Stream Postgres changes",
            description="CDC stream from Postgres.",
        ),
    )
)


@pytest.fixture
def store() -> InMemoryRunLogStore:
    s = InMemoryRunLogStore()
    s.logs[("acme", "run-42")] = {
        "run_id": "run-42",
        "tenant": "acme",
        "outcome": "ok",
        "attempts": 1,
    }
    return s


@pytest.fixture
def app(store: InMemoryRunLogStore) -> FastAPI:
    return create_app(
        settings=Settings(),
        catalog=CATALOG,
        dispatcher=InMemoryDispatcher(),
        run_log_store=store,
    )


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


class TestInitializeAdvertisesResourcesAndPrompts:
    async def test_capabilities_include_resources_and_prompts(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post("/mcp", headers=HEADERS, json=_rpc("initialize"))
        caps = resp.json()["result"]["capabilities"]
        assert "resources" in caps
        assert "prompts" in caps


class TestResourcesList:
    async def test_lists_schema_uris_for_tenant(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp", headers=HEADERS, json=_rpc("resources/list")
        )
        uris = [r["uri"] for r in resp.json()["result"]["resources"]]
        assert uris == ["cf://schema/salesforce-orders/list_orders"]

    async def test_other_tenant_sees_own_resources_only(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers={"X-CF-Tenant": "beta"},
            json=_rpc("resources/list"),
        )
        uris = [r["uri"] for r in resp.json()["result"]["resources"]]
        assert uris == ["cf://schema/postgres-cdc/stream_changes"]


class TestResourcesRead:
    async def test_reads_schema_resource(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "resources/read",
                {"uri": "cf://schema/salesforce-orders/list_orders"},
            ),
        )
        body = resp.json()
        contents = body["result"]["contents"]
        assert contents[0]["uri"] == "cf://schema/salesforce-orders/list_orders"
        assert contents[0]["mimeType"] == "application/schema+json"
        assert "\"since\"" in contents[0]["text"]

    async def test_reads_run_log_resource(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("resources/read", {"uri": "cf://run/run-42"}),
        )
        body = resp.json()
        assert "\"run_id\": \"run-42\"" in body["result"]["contents"][0]["text"]

    async def test_run_log_from_another_tenant_is_hidden(
        self, client: AsyncClient
    ) -> None:
        # ``run-42`` belongs to acme; a beta client asking must not see it.
        resp = await client.post(
            "/mcp",
            headers={"X-CF-Tenant": "beta"},
            json=_rpc("resources/read", {"uri": "cf://run/run-42"}),
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED

    async def test_unknown_scheme_is_capability_not_exposed(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("resources/read", {"uri": "http://external/thing"}),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED

    async def test_missing_uri_is_invalid_params(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("resources/read", {}),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.INVALID_PARAMS


class TestPromptsList:
    async def test_lists_curated_prompts(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp", headers=HEADERS, json=_rpc("prompts/list")
        )
        names = {p["name"] for p in resp.json()["result"]["prompts"]}
        assert names == {
            "list-unpaid-invoices",
            "diff-salesforce-vs-postgres",
            "replay-dlq-for-connector",
        }


class TestPromptsGet:
    async def test_fills_required_arguments(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "prompts/get",
                {
                    "name": "diff-salesforce-vs-postgres",
                    "arguments": {"since": "2025-01-01T00:00:00Z"},
                },
            ),
        )
        messages = resp.json()["result"]["messages"]
        assert "2025-01-01T00:00:00Z" in messages[0]["content"]["text"]

    async def test_missing_required_argument_is_invalid_params(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "prompts/get",
                {"name": "diff-salesforce-vs-postgres", "arguments": {}},
            ),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.INVALID_PARAMS

    async def test_optional_argument_defaults_to_empty(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "prompts/get",
                {"name": "list-unpaid-invoices", "arguments": {}},
            ),
        )
        messages = resp.json()["result"]["messages"]
        text = messages[0]["content"]["text"]
        # "{since_clause}" resolves to the empty string when unset.
        assert "{since_clause}" not in text

    async def test_unknown_prompt_is_capability_not_exposed(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("prompts/get", {"name": "does-not-exist", "arguments": {}}),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED

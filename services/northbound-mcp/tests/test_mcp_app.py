"""HTTP tests for the MCP JSON-RPC surface."""

from __future__ import annotations

from httpx import AsyncClient

from northbound_mcp import DispatchResult, InMemoryDispatcher
from northbound_mcp.jsonrpc import JSONRPCErrorCode


def _rpc(method: str, params: object | None = None, *, id: int | str = 1) -> dict:
    body: dict[str, object] = {"jsonrpc": "2.0", "method": method, "id": id}
    if params is not None:
        body["params"] = params
    return body


HEADERS = {"X-CF-Tenant": "acme"}


class TestHealth:
    async def test_healthz(self, client: AsyncClient) -> None:
        resp = await client.get("/v1/mcp/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


class TestInitialize:
    async def test_returns_capabilities_and_server_info(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post("/mcp", headers=HEADERS, json=_rpc("initialize"))
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == 1
        result = body["result"]
        assert "protocolVersion" in result
        assert result["capabilities"]["tools"] == {"listChanged": False}
        assert result["serverInfo"]["name"] == "connector-framework"


class TestToolsList:
    async def test_lists_tools_for_tenant_only(self, client: AsyncClient) -> None:
        resp = await client.post("/mcp", headers=HEADERS, json=_rpc("tools/list"))
        assert resp.status_code == 200
        tools = resp.json()["result"]["tools"]
        names = [t["name"] for t in tools]
        # acme's two connector tools, not beta's.
        # Phase 8: tools/list advertises the primary ``__`` form only.
        connector_names = {n for n in names if not n.startswith("cf-sidekick__")}
        assert connector_names == {
            "salesforce-orders__list_orders",
            "salesforce-orders__get_order",
        }
        # B-D2: the embedded cf-sidekick discovery tools are always advertised.
        assert "cf-sidekick__capabilities_discover" in names
        assert "cf-sidekick__capability_details" in names

    async def test_other_tenant_sees_own_tools(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers={"X-CF-Tenant": "beta"},
            json=_rpc("tools/list"),
        )
        tools = resp.json()["result"]["tools"]
        names = [t["name"] for t in tools]
        connector_names = [n for n in names if not n.startswith("cf-sidekick__")]
        assert connector_names == ["postgres-cdc__stream_changes"]

    async def test_unknown_tenant_sees_no_tools(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers={"X-CF-Tenant": "nobody"},
            json=_rpc("tools/list"),
        )
        tools = resp.json()["result"]["tools"]
        names = [t["name"] for t in tools]
        # No connector tools for an unknown tenant — but cf-sidekick is still
        # advertised (it's a tenant-agnostic meta-tool; results are scoped).
        assert [n for n in names if not n.startswith("cf-sidekick__")] == []
        assert "cf-sidekick__capabilities_discover" in names


class TestToolsCall:
    async def test_dispatches_to_the_registered_capability(
        self,
        client: AsyncClient,
        dispatcher: InMemoryDispatcher,
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "tools/call",
                {
                    # Primary Phase 8 form.
                    "name": "salesforce-orders__list_orders",
                    "arguments": {"since": "2025-01-01T00:00:00Z", "limit": 5},
                },
            ),
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["result"]["isError"] is False
        # Default responder echoes the input into a single record.
        content = body["result"]["content"]
        assert content[0]["type"] == "json"
        assert content[0]["json"]["records"] == [
            {"echo": {"since": "2025-01-01T00:00:00Z", "limit": 5}}
        ]
        assert len(dispatcher.calls) == 1
        req = dispatcher.calls[0]
        assert req.connector == "salesforce-orders"
        assert req.capability == "list_orders"
        assert req.tenant == "acme"

    async def test_unknown_tool_returns_capability_not_exposed(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "tools/call",
                {"name": "unknown.thing", "arguments": {}},
            ),
        )
        body = resp.json()
        assert body["result"] is None
        assert body["error"]["code"] == JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED

    async def test_other_tenant_cannot_call_our_tools(
        self, client: AsyncClient
    ) -> None:
        # ``salesforce-orders__list_orders`` is exposed to acme, not beta.
        resp = await client.post(
            "/mcp",
            headers={"X-CF-Tenant": "beta"},
            json=_rpc(
                "tools/call",
                {"name": "salesforce-orders__list_orders", "arguments": {}},
            ),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.CAPABILITY_NOT_EXPOSED

    async def test_legacy_dot_name_is_accepted_as_alias(
        self,
        client: AsyncClient,
        dispatcher: InMemoryDispatcher,
    ) -> None:
        # Phase 8: ``tools/list`` advertises ``__`` only, but ``tools/call``
        # still resolves the legacy ``.`` form for a full deprecation cycle.
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc(
                "tools/call",
                {
                    "name": "salesforce-orders.list_orders",
                    "arguments": {"since": "2025-01-01T00:00:00Z", "limit": 1},
                },
            ),
        )
        body = resp.json()
        assert body["result"]["isError"] is False
        assert dispatcher.calls[-1].capability == "list_orders"

    async def test_missing_name_is_invalid_params(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("tools/call", {"arguments": {}}),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.INVALID_PARAMS

    async def test_positional_params_are_invalid_params(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json=_rpc("tools/call", ["salesforce-orders__list_orders", {}]),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.INVALID_PARAMS

    async def test_dispatcher_failure_becomes_tool_dispatch_failed(
        self,
        catalog,  # noqa: ANN001 - pytest fixture
    ) -> None:
        # Rebuild the app with a responder that always fails so we can
        # observe the JSON-RPC error mapping without touching the shared
        # dispatcher fixture.
        from httpx import ASGITransport, AsyncClient as _AsyncClient  # noqa: PLC0415

        from northbound_mcp import InMemoryDispatcher, Settings, create_app  # noqa: PLC0415

        def _fail(req):  # type: ignore[no-untyped-def]
            return DispatchResult(
                ok=False,
                run_id=req.run_id,
                error_type="TerminalError",
                error_message="target unreachable",
            )

        d = InMemoryDispatcher(responder=_fail)
        app = create_app(settings=Settings(), catalog=catalog, dispatcher=d)
        transport = ASGITransport(app=app)
        async with _AsyncClient(transport=transport, base_url="http://t") as c:
            resp = await c.post(
                "/mcp",
                headers=HEADERS,
                json=_rpc(
                    "tools/call",
                    {
                        "name": "salesforce-orders__list_orders",
                        "arguments": {},
                    },
                ),
            )
            assert resp.json()["error"]["code"] == JSONRPCErrorCode.TOOL_DISPATCH_FAILED


class TestProtocolErrors:
    async def test_invalid_json_is_parse_error(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            content=b"not json",
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.PARSE_ERROR

    async def test_missing_jsonrpc_version_is_invalid_request(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json={"method": "initialize", "id": 1},
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.INVALID_REQUEST

    async def test_unknown_method_is_method_not_found(
        self, client: AsyncClient
    ) -> None:
        resp = await client.post("/mcp", headers=HEADERS, json=_rpc("mystery/thing"))
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.METHOD_NOT_FOUND

    async def test_notifications_are_ack_only(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/mcp",
            headers=HEADERS,
            json={
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                # Notifications typically have no id, but the response must
                # not carry an error either way.
                "id": None,
            },
        )
        body = resp.json()
        assert body["error"] is None
        assert body["result"] == {}
"""Tests for cf-sidekick discovery (B-D2; docs/connectors/connector_discovery.md §3).

Covers the v1 lexical ranking, tenant scoping, ``connection_required``
logic, and the end-to-end MCP surface (tools/list advertises the two
meta-tools; tools/call routes them without a connector dispatch).
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from northbound_mcp.catalog import ExposedCapability, ToolCatalog
from northbound_mcp.sidekick import (
    DETAILS_TOOL,
    DISCOVER_TOOL,
    capabilities_discover,
    capability_details,
    is_sidekick_tool,
    sidekick_tools,
)


def _catalog() -> ToolCatalog:
    return ToolCatalog(
        entries=(
            ExposedCapability(
                tenant="dev",
                connector="aws-s3",
                connector_version="0.1.0",
                capability="list_objects",
                title="AWS S3 · list objects",
                description="List files/objects under a bucket prefix. Read-only.",
                input_schema={"type": "object", "properties": {"prefix": {"type": "string"}}},
            ),
            ExposedCapability(
                tenant="dev",
                connector="github",
                connector_version="0.2.0",
                capability="list_issues",
                title="GitHub · list issues",
                description="List repository issues.",
                input_schema={"type": "object"},
            ),
            ExposedCapability(
                tenant="other",
                connector="servicenow",
                connector_version="0.1.0",
                capability="list_incidents",
                title="ServiceNow · list incidents",
                description="List incident records.",
                input_schema={"type": "object"},
            ),
        )
    )


async def _two_s3(tenant: str, connector: str) -> list[dict[str, str]]:
    if connector == "aws-s3":
        return [
            {"handle": "cxn_prod", "name": "aws-s3-prod"},
            {"handle": "cxn_eu", "name": "aws-s3-eu"},
        ]
    return []


async def _one(tenant: str, connector: str) -> list[dict[str, str]]:
    return [{"handle": "cxn_only", "name": f"{connector}-only"}]


class TestRanking:
    async def test_query_matches_by_keyword(self) -> None:
        res = await capabilities_discover(
            catalog=_catalog(), tenant="dev", query="list files in a bucket"
        )
        matches = res["matches"]
        assert matches, "expected at least one match"
        # S3 list_objects should rank first (bucket/objects/files overlap).
        assert matches[0]["tool"] == "aws-s3__list_objects"
        assert matches[0]["score"] > 0

    async def test_results_are_tenant_scoped(self) -> None:
        # 'incident' only exists in tenant 'other' → dev must not see it.
        res = await capabilities_discover(
            catalog=_catalog(), tenant="dev", query="incident"
        )
        assert res["matches"] == []
        res2 = await capabilities_discover(
            catalog=_catalog(), tenant="other", query="incident"
        )
        assert [m["tool"] for m in res2["matches"]] == ["servicenow__list_incidents"]

    async def test_empty_query_returns_no_matches(self) -> None:
        res = await capabilities_discover(catalog=_catalog(), tenant="dev", query="   ")
        assert res["matches"] == []

    async def test_limit_caps_results(self) -> None:
        res = await capabilities_discover(
            catalog=_catalog(), tenant="dev", query="list", limit=1
        )
        assert len(res["matches"]) == 1

    async def test_connections_enriched_when_provider_present(self) -> None:
        res = await capabilities_discover(
            catalog=_catalog(),
            tenant="dev",
            query="list objects bucket",
            connection_provider=_two_s3,
        )
        top = res["matches"][0]
        assert top["tool"] == "aws-s3__list_objects"
        assert [c["handle"] for c in top["connections"]] == ["cxn_prod", "cxn_eu"]
        assert "connection" in top["hint"]  # >1 → prompt for a handle


class TestCapabilityDetails:
    async def test_connection_required_when_multiple(self) -> None:
        res = await capability_details(
            catalog=_catalog(),
            tenant="dev",
            tools=["aws-s3__list_objects"],
            connection_provider=_two_s3,
        )
        [tool] = res["tools"]
        assert tool["connection_required"] is True
        # The connection property is advertised with the valid handles.
        enum = tool["inputSchema"]["properties"]["connection"]["enum"]
        assert enum == ["cxn_prod", "cxn_eu"]

    async def test_connection_not_required_when_single(self) -> None:
        res = await capability_details(
            catalog=_catalog(),
            tenant="dev",
            tools=["github__list_issues"],
            connection_provider=_one,
        )
        [tool] = res["tools"]
        assert tool["connection_required"] is False

    async def test_unexposed_tool_is_omitted(self) -> None:
        # servicenow belongs to 'other'; dev asking for it gets nothing back
        # (no cross-tenant existence oracle).
        res = await capability_details(
            catalog=_catalog(), tenant="dev", tools=["servicenow__list_incidents"]
        )
        assert res["tools"] == []


class TestToolDescriptors:
    def test_sidekick_tools_shape(self) -> None:
        tools = sidekick_tools()
        names = {t["name"] for t in tools}
        assert names == {DISCOVER_TOOL, DETAILS_TOOL}
        for t in tools:
            assert t["inputSchema"]["type"] == "object"

    def test_is_sidekick_tool(self) -> None:
        assert is_sidekick_tool(DISCOVER_TOOL)
        assert is_sidekick_tool(DETAILS_TOOL)
        assert not is_sidekick_tool("aws-s3__list_objects")


# ---------------------------------------------------------------------------
# End-to-end over the MCP HTTP surface
# ---------------------------------------------------------------------------


class TestSidekickOverMcp:
    @pytest.fixture
    def _client_catalog(self) -> ToolCatalog:
        return _catalog()

    async def test_discover_over_mcp(self, client: AsyncClient) -> None:
        # `client` uses the conftest catalog (tenant 'acme' has salesforce
        # tools). Discover should find the orders tool for a matching query.
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": DISCOVER_TOOL,
                "arguments": {"query": "salesforce orders"},
            },
        }
        resp = await client.post("/mcp", headers={"X-CF-Tenant": "acme"}, json=body)
        assert resp.status_code == 200
        result = resp.json()["result"]
        assert result["isError"] is False
        payload = result["content"][0]["json"]
        tools = [m["tool"] for m in payload["matches"]]
        assert "salesforce-orders__list_orders" in tools

    async def test_discover_requires_query(self, client: AsyncClient) -> None:
        body = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": DISCOVER_TOOL, "arguments": {}},
        }
        resp = await client.post("/mcp", headers={"X-CF-Tenant": "acme"}, json=body)
        assert resp.json()["error"]["message"].lower().find("query") >= 0

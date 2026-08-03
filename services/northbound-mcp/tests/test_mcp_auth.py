"""Phase 8 tests: OAuth 2.1 resource-server behaviour of northbound-mcp.

These tests use ``AllowAllVerifier`` (via a ``keycloak`` auth_mode with
the verifier overridden) so we can drive the production code path with
scope-based tokens without standing up Keycloak or minting real JWTs.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from cf_auth import AllowAllVerifier, TokenVerificationError, VerifiedPrincipal
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from northbound_mcp import (
    ExposedCapability,
    InMemoryDispatcher,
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


CATALOG_ENTRIES = (
    ExposedCapability(
        tenant="acme",
        connector="salesforce-orders",
        connector_version="0.1.0",
        capability="list_orders",
        title="List Salesforce orders",
        description="Fetch Salesforce Orders records updated since a cursor.",
    ),
    ExposedCapability(
        tenant="acme",
        connector="salesforce-orders",
        connector_version="0.1.0",
        capability="get_order",
        title="Get one Salesforce order",
        description="Fetch a single Salesforce order by id.",
    ),
    ExposedCapability(
        tenant="acme",
        connector="postgres-cdc",
        connector_version="0.1.0",
        capability="stream_changes",
        title="Stream Postgres changes",
        description="CDC stream from a Postgres source.",
    ),
)


class _ScopedVerifier:
    """Test verifier that mints a principal from a scoped bearer token.

    Token grammar (dev-only, tests-only):
        ``t:<tenant>:<scope1>,<scope2>,...``

    A token that doesn't start with ``t:`` raises
    :class:`TokenVerificationError`.
    """

    async def verify(
        self, bearer_token: str, *, hints=None  # noqa: ANN001, ARG002
    ) -> VerifiedPrincipal:
        if not bearer_token.startswith("t:"):
            from cf_auth import InvalidTokenError

            raise InvalidTokenError("malformed test token")
        _, tenant, scopes_csv = bearer_token.split(":", 2)
        scopes = (
            frozenset(scopes_csv.split(",")) if scopes_csv else frozenset()
        )
        return VerifiedPrincipal(
            tenant=tenant,
            subject="test-user",
            scopes=scopes,
            audience=("cf-mcp",),
            issuer="test-issuer",
            claims={},
        )


def _prod_settings() -> Settings:
    return Settings(
        auth_mode="keycloak",
        # These aren't consulted because we inject our own verifier.
        keycloak_issuer="https://kc/realms/acme",
        keycloak_audience="cf-mcp",
    )


@pytest.fixture
def catalog() -> ToolCatalog:
    return ToolCatalog(entries=CATALOG_ENTRIES)


@pytest.fixture
def dispatcher() -> InMemoryDispatcher:
    return InMemoryDispatcher()


@pytest.fixture
def app_prod(catalog: ToolCatalog, dispatcher: InMemoryDispatcher) -> FastAPI:
    return create_app(
        settings=_prod_settings(),
        catalog=catalog,
        dispatcher=dispatcher,
        verifier=_ScopedVerifier(),
    )


@pytest_asyncio.fixture
async def client_prod(app_prod: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app_prod)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Missing / malformed tokens
# ---------------------------------------------------------------------------


class TestBearerRequired:
    async def test_missing_authorization_is_unauthorized(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post("/mcp", json=_rpc("tools/list"))
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.UNAUTHORIZED
        assert body["error"]["data"]["reason"] == "missing_bearer"

    async def test_malformed_token_is_unauthorized(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp", headers=_auth("not-a-real-token"), json=_rpc("tools/list")
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.UNAUTHORIZED
        assert body["error"]["data"]["reason"] == "invalid_token"

    async def test_initialize_in_prod_still_requires_bearer(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post("/mcp", json=_rpc("initialize"))
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.UNAUTHORIZED


# ---------------------------------------------------------------------------
# Tenant resolution from token
# ---------------------------------------------------------------------------


class TestTenantFromToken:
    async def test_tools_list_uses_token_tenant(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:mcp:call:salesforce-orders__list_orders"),
            json=_rpc("tools/list"),
        )
        body = resp.json()
        names = [t["name"] for t in body["result"]["tools"]]
        # Only the scoped connector tool is visible (cf-sidekick meta-tools
        # are always advertised regardless of connector scope — B-D2).
        connector_names = [n for n in names if not n.startswith("cf-sidekick__")]
        assert connector_names == ["salesforce-orders__list_orders"]

    async def test_wildcard_scope_reveals_connector_tools(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:mcp:call:salesforce-orders__*"),
            json=_rpc("tools/list"),
        )
        names = {t["name"] for t in resp.json()["result"]["tools"]}
        connector_names = {n for n in names if not n.startswith("cf-sidekick__")}
        assert connector_names == {
            "salesforce-orders__list_orders",
            "salesforce-orders__get_order",
        }

    async def test_tenant_header_mismatch_is_forbidden(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers={
                **_auth("t:acme:mcp:call:salesforce-orders__list_orders"),
                "X-CF-Tenant": "beta",
            },
            json=_rpc("tools/list"),
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.FORBIDDEN
        assert body["error"]["data"]["reason"] == "tenant_mismatch"


# ---------------------------------------------------------------------------
# Scope enforcement on tools/call
# ---------------------------------------------------------------------------


class TestScopeGate:
    async def test_call_without_scope_is_forbidden(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:mcp:call:postgres-cdc__stream_changes"),
            json=_rpc(
                "tools/call",
                {"name": "salesforce-orders__list_orders", "arguments": {}},
            ),
        )
        body = resp.json()
        assert body["error"]["code"] == JSONRPCErrorCode.FORBIDDEN
        assert (
            body["error"]["data"]["required_scope"]
            == "mcp:call:salesforce-orders__list_orders"
        )

    async def test_call_with_exact_scope_succeeds(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:mcp:call:salesforce-orders__list_orders"),
            json=_rpc(
                "tools/call",
                {"name": "salesforce-orders__list_orders", "arguments": {"x": 1}},
            ),
        )
        assert resp.json()["result"]["isError"] is False

    async def test_call_with_wildcard_scope_succeeds(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:mcp:call:salesforce-orders__*"),
            json=_rpc(
                "tools/call",
                {"name": "salesforce-orders__get_order", "arguments": {}},
            ),
        )
        assert resp.json()["result"]["isError"] is False

    async def test_legacy_dot_tool_still_needs_scope(
        self, client_prod: AsyncClient
    ) -> None:
        # Legacy call form must go through the same scope gate.
        resp = await client_prod.post(
            "/mcp",
            headers=_auth("t:acme:no.scopes.at.all"),
            json=_rpc(
                "tools/call",
                {"name": "salesforce-orders.list_orders", "arguments": {}},
            ),
        )
        assert resp.json()["error"]["code"] == JSONRPCErrorCode.FORBIDDEN


# ---------------------------------------------------------------------------
# Anti-token-passthrough (slice 8.4)
# ---------------------------------------------------------------------------


class TestPassthroughGuard:
    async def test_bearer_like_secret_ref_is_stripped(
        self,
        client_prod: AsyncClient,
        dispatcher: InMemoryDispatcher,
    ) -> None:
        token = "t:acme:mcp:call:salesforce-orders__list_orders"
        resp = await client_prod.post(
            "/mcp",
            headers=_auth(token),
            json=_rpc(
                "tools/call",
                {
                    "name": "salesforce-orders__list_orders",
                    "arguments": {},
                    "secret_refs": {
                        "auth": "Bearer ey.smuggled.jwt",
                        "sf_token": "vault://kv/data/acme/salesforce#token",
                    },
                },
            ),
        )
        body = resp.json()
        assert body["result"]["isError"] is False
        # Warning is surfaced to the caller.
        warnings = body["result"].get("warnings") or []
        assert len(warnings) == 1
        assert warnings[0]["code"] == "passthrough_secret_stripped"
        assert warnings[0]["keys"] == ["auth"]
        # The dispatcher never saw the bearer-like value.
        forwarded = dispatcher.calls[-1].secret_refs
        assert "auth" not in forwarded
        assert forwarded == {"sf_token": "vault://kv/data/acme/salesforce#token"}

    async def test_echoed_inbound_token_is_stripped(
        self,
        client_prod: AsyncClient,
        dispatcher: InMemoryDispatcher,
    ) -> None:
        token = "t:acme:mcp:call:salesforce-orders__list_orders"
        # Same string that arrived in Authorization also planted in a
        # secret_ref — the guard must remove it.
        resp = await client_prod.post(
            "/mcp",
            headers=_auth(token),
            json=_rpc(
                "tools/call",
                {
                    "name": "salesforce-orders__list_orders",
                    "arguments": {},
                    "secret_refs": {"stolen": token},
                },
            ),
        )
        assert resp.json()["result"]["isError"] is False
        forwarded = dispatcher.calls[-1].secret_refs
        assert "stolen" not in forwarded


# ---------------------------------------------------------------------------
# Streamable HTTP (slice 8.5)
# ---------------------------------------------------------------------------


class TestStreamableHTTP:
    async def test_get_returns_sse_with_session_header(
        self, client_prod: AsyncClient
    ) -> None:
        # httpx will read the stream to completion; the endpoint yields
        # one initial frame and closes. That's enough to prove the
        # SSE framing.
        resp = await client_prod.get("/mcp")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers.get("Mcp-Session-Id")
        text = resp.text
        assert "event: session" in text
        assert "sessionId" in text

    async def test_session_id_is_echoed_when_supplied(
        self, client_prod: AsyncClient
    ) -> None:
        resp = await client_prod.get("/mcp", headers={"Mcp-Session-Id": "abc123"})
        assert resp.headers["Mcp-Session-Id"] == "abc123"

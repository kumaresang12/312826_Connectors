"""Unit tests for GenesysConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches Genesys.
The 9-method contract is exercised by ``TestContract``; OAuth2 client-credentials
(Basic-auth token exchange), pageNumber pagination, get_user, the
set_routing_status action lane, the error taxonomy, and the poison path get
their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_genesys import POISON_MARKER, GenesysConnector, HTTPResponse
from cf_core import (
    Capability,
    CapabilityMode,
    ConnectionConfig,
    ExecutionPlan,
    HealthStatus,
    SecretRef,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NotFoundError,
    RateLimitedError,
    RunContext,
    TerminalError,
    TransientTargetError,
)

_SECRET_REF = "vault://kv/data/tenants/acme/genesys#client_secret"
_TOKEN = "genesys-token-xyz"


class FakeHTTPClient:
    """Deterministic fake. First POST = token; GET/PATCH = API calls."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        patch_response: tuple[int, Any] | None = None,
        token_status: int = 200,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._patch_response = patch_response or (200, {"status": "ok"})
        self._token_status = token_status
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []
        self.patches: list[dict[str, Any]] = []
        self._idx = 0

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.posts.append({"url": url, "data": data, "headers": dict(headers or {})})
        if self._token_status != 200:
            return HTTPResponse(self._token_status, {})
        return HTTPResponse(200, {"access_token": _TOKEN, "token_type": "bearer"})

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.gets.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {})
        if self._idx >= len(self._get_responses):
            return HTTPResponse(200, {"entities": []})
        status, body = self._get_responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)

    async def patch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.patches.append({"url": url, "json": json, "headers": dict(headers or {})})
        status, body = self._patch_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"client_id": "cid-1"}
    for key in ("client_id", "api_base_url", "login_base_url", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="genesys",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, with_resolver: bool = True) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_SECRET_REF, "shhh")
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle(),
    )


async def _drain(
    conn: GenesysConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(GenesysConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await GenesysConnector().spec()
        assert pkg.name == "genesys"
        assert {c.name for c in pkg.capabilities} == {
            "list_users", "list_queues", "get_user", "set_routing_status"
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await GenesysConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_users")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await GenesysConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_client_id(self) -> None:
        with pytest.raises(ConfigError, match="client_id"):
            await GenesysConnector().validate(make_config(client_id=""))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="api_base_url"):
            await GenesysConnector().validate(make_config(api_base_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await GenesysConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await GenesysConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"User", "Queue"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="user_id"):
            await GenesysConnector().plan(make_config(), "get_user", {})

    async def test_plan_routing_requires_valid_status(self) -> None:
        with pytest.raises(ConfigError, match="status"):
            await GenesysConnector().plan(
                make_config(), "set_routing_status", {"user_id": "u1", "status": "NOPE"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await GenesysConnector().plan(make_config(), "delete_org", {})

    async def test_health(self) -> None:
        assert (await GenesysConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await GenesysConnector().health(make_config(client_id=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (client-credentials)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_uses_basic_auth_and_bearer_on_calls(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"entities": [{"id": "u1"}]})])
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.posts[0]
        assert token_call["url"].endswith("/oauth/token")
        expected_basic = base64.b64encode(b"cid-1:shhh").decode()
        assert token_call["headers"]["Authorization"] == f"Basic {expected_basic}"
        assert token_call["data"] == {"grant_type": "client_credentials"}
        assert http.gets[0]["headers"]["Authorization"] == f"Bearer {_TOKEN}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_users_paginates_by_page_number(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"entities": [{"id": "u1"}], "pageCount": 2, "pageNumber": 1}),
                (200, {"entities": [{"id": "u2"}], "pageCount": 2, "pageNumber": 2}),
            ]
        )
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["u1", "u2"]
        assert http.gets[1]["params"]["pageNumber"] == 2

    async def test_list_queues_hits_routing_path(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"entities": [{"id": "q1"}]})])
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_queues", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["q1"]
        assert http.gets[0]["url"].endswith("/api/v2/routing/queues")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"entities": [{"id": f"u{i}"} for i in range(100)], "pageCount": 5})
            ]
        )
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_user(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "u1", "name": "Alice"})])
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_user", {"user_id": "u1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["name"] == "Alice"

    async def test_get_user_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_user", {"user_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (set_routing_status)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_set_routing_status_patches(self) -> None:
        http = FakeHTTPClient(patch_response=(200, {"status": "AWAY"}))
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "set_routing_status", {"user_id": "u1", "status": "away"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["status"] == "AWAY"
        assert http.patches[0]["url"].endswith("/api/v2/users/u1/routingstatus")
        assert http.patches[0]["json"] == {"status": "AWAY"}

    async def test_set_routing_status_server_error_transient(self) -> None:
        http = FakeHTTPClient(patch_response=(503, {}))
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "set_routing_status", {"user_id": "u1", "status": "IDLE"}
        )
        with pytest.raises(TransientTargetError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Error taxonomy + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (429, RateLimitedError),
            (401, AuthError),
            (404, NotFoundError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_http_status_maps(self, status: int, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"entities": [{"id": "u1", POISON_MARKER: True}]})]
        )
        conn = GenesysConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

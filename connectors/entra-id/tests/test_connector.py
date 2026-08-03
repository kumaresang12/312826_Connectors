"""Unit tests for EntraIdConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
Microsoft Graph. The 9-method contract is exercised by ``TestContract``; the
Entra token exchange, nextLink pagination, single-user fetch, error taxonomy,
and poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_entra_id import (
    POISON_MARKER,
    EntraIdConnector,
    HTTPResponse,
)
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

_TENANT = "contoso.onmicrosoft.com"
_CS = "vault://kv/data/tenants/acme/entra-id#client_secret"


class FakeHTTPClient:
    """Deterministic Graph fake (token POST + ordered GET responses)."""

    def __init__(
        self,
        *,
        token: str = "graph-tok",
        token_status: int = 200,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
    ) -> None:
        self._token = token
        self._token_status = token_status
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self.get_calls: list[tuple[str, dict[str, Any]]] = []
        self.post_calls: list[tuple[str, dict[str, Any]]] = []
        self._idx = 0

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.post_calls.append((url, dict(data or {})))
        if self._token_status != 200:
            return HTTPResponse(self._token_status, {"error": "invalid_client"})
        return HTTPResponse(200, {"access_token": self._token, "token_type": "Bearer"})

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.get_calls.append((url, dict(params or {})))
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {"error": {"message": "boom"}})
        if self._idx >= len(self._responses):
            return HTTPResponse(200, {"value": []})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_CS)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "tenant_id": overrides.pop("tenant_id", _TENANT),
        "client_id": overrides.pop("client_id", "app-1"),
    }
    for key in ("graph_base_url", "login_base_url", "user_select", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="entra-id",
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
        resolver.register(_CS, "app-secret")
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
    conn: EntraIdConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _user(uid: str, **extra: Any) -> dict[str, Any]:
    rec = {"id": uid, "displayName": f"User {uid}", "userPrincipalName": f"u{uid}@x.io"}
    rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(EntraIdConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await EntraIdConnector().spec()
        assert pkg.name == "entra-id"
        assert pkg.version == "0.1.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"list_users", "list_groups", "list_group_members", "get_user"}

    async def test_spec_list_users_advertises_pagination(self) -> None:
        pkg = await EntraIdConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_users")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_declares_no_ingestion_corpus(self) -> None:
        pkg = await EntraIdConnector().spec()
        assert pkg.ingestion == ()

    async def test_spec_client_secret_is_required_secret(self) -> None:
        pkg = await EntraIdConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["client_secret"].type == "secret"
        assert by_name["client_secret"].required is True

    async def test_validate_requires_tenant_id(self) -> None:
        cfg = ConnectionConfig(
            connector="entra-id",
            connector_version="0.1.0",
            tenant="acme",
            values={"client_id": "app"},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="tenant_id"):
            await EntraIdConnector().validate(cfg)

    async def test_validate_requires_client_secret_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="entra-id",
            connector_version="0.1.0",
            tenant="acme",
            values={"tenant_id": _TENANT, "client_id": "app"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="client_secret"):
            await EntraIdConnector().validate(cfg)

    async def test_validate_rejects_out_of_range_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await EntraIdConnector().validate(make_config(page_size=5000))

    async def test_validate_accepts_good_config(self) -> None:
        await EntraIdConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await EntraIdConnector().discover(make_config())
        names = {o["name"] for o in cat["objects"]}
        assert names == {"User", "Group"}

    async def test_plan_list_users_stable_id(self) -> None:
        p1 = await EntraIdConnector().plan(make_config(), "list_users", {})
        p2 = await EntraIdConnector().plan(make_config(), "list_users", {})
        assert p1.plan_id == p2.plan_id

    async def test_plan_group_members_requires_group_id(self) -> None:
        with pytest.raises(ConfigError, match="group_id"):
            await EntraIdConnector().plan(make_config(), "list_group_members", {})

    async def test_plan_get_user_requires_user_id(self) -> None:
        with pytest.raises(ConfigError, match="user_id"):
            await EntraIdConnector().plan(make_config(), "get_user", {})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await EntraIdConnector().plan(make_config(), "delete_user", {})

    async def test_health_reports_healthy_on_good_config(self) -> None:
        report = await EntraIdConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_reports_unhealthy_on_bad_config(self) -> None:
        report = await EntraIdConnector().health(make_config(page_size=5000))
        assert report.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (Entra token exchange)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_exchange_uses_client_credentials_scope(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": []})])
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        await _drain(conn, make_context(), cfg, plan)
        assert len(http.post_calls) == 1
        url, data = http.post_calls[0]
        assert url == f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
        assert data["grant_type"] == "client_credentials"
        assert data["scope"] == "https://graph.microsoft.com/.default"
        assert data["client_secret"] == "app-secret"

    async def test_token_endpoint_failure_raises_auth_error(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": []})])
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Directory reads (pagination)
# ---------------------------------------------------------------------------


class TestDirectoryReads:
    async def test_list_users_follows_nextlink_and_selects(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [_user("1")], "@odata.nextLink": "https://g/users2"}),
                (200, {"value": [_user("2")]}),
            ]
        )
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["1", "2"]
        assert "$select" in http.get_calls[0][1]
        assert http.get_calls[1][0] == "https://g/users2"

    async def test_list_groups_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [{"id": "g1"}], "@odata.nextLink": "https://g/groups2"}),
                (200, {"value": [{"id": "g2"}]}),
            ]
        )
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_groups", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["g1", "g2"]

    async def test_list_group_members_hits_group_url(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": [_user("m1")]})])
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_group_members", {"group_id": "grp-9"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["m1"]
        assert "/groups/grp-9/members" in http.get_calls[0][0]

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"value": [_user(str(i)) for i in range(10)]})]
        )
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_user_returns_single(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _user("abc"))])
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_user", {"user_id": "abc"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["id"] == "abc"

    async def test_get_user_missing_raises_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_user", {"user_id": "nope"})
        with pytest.raises(NotFoundError):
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
            (403, AuthError),
            (404, NotFoundError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_get_status_maps_to_taxonomy(
        self, status: int, exc: type[Exception]
    ) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"value": [_user("p1", **{POISON_MARKER: True})]})]
        )
        conn = EntraIdConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

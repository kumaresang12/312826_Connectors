"""Unit tests for MicrosoftTeamsConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
Microsoft Graph. The 9-method contract is exercised by ``TestContract``;
the client-credentials token exchange, @odata.nextLink pagination,
post_message, error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_microsoft_teams import (
    POISON_MARKER,
    HTTPResponse,
    MicrosoftTeamsConnector,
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

_SECRET_REF = "vault://kv/data/tenants/acme/teams#client_secret"
_TOKEN = {"access_token": "graph-token", "token_type": "Bearer", "expires_in": 3600}


class FakeHTTPClient:
    """Deterministic Graph fake.

    First POST is always the OAuth token exchange (returns ``_TOKEN`` unless
    ``token_status`` forces an error). ``get_responses`` feeds successive GETs;
    ``get_status`` forces an error on every GET. ``post_response`` is used for
    the *second* POST onward (post_message).
    """

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, dict[str, Any]] | None = None,
        token_status: int = 200,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (201, {"id": "msg-1"})
        self._token_status = token_status
        self.get_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.post_calls: list[dict[str, Any]] = []
        self._idx = 0
        self._token_issued = False

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.get_calls.append((url, dict(params or {}), dict(headers or {})))
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {})
        if self._idx >= len(self._responses):
            return HTTPResponse(200, {"value": []})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.post_calls.append(
            {"url": url, "headers": dict(headers or {}), "data": data, "json": json}
        )
        if not self._token_issued:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, dict(_TOKEN))
        status, body = self._post_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "tenant_id": "contoso.onmicrosoft.com",
        "client_id": "app-123",
    }
    for key in (
        "graph_base_url", "login_base_url", "default_team_id",
        "default_channel_id", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    for key in ("tenant_id", "client_id"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="microsoft-teams",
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
        resolver.register(_SECRET_REF, "the-secret")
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
    conn: MicrosoftTeamsConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _page(items: list[dict[str, Any]], next_link: str = "") -> dict[str, Any]:
    body: dict[str, Any] = {"value": items}
    if next_link:
        body["@odata.nextLink"] = next_link
    return body


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(MicrosoftTeamsConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await MicrosoftTeamsConnector().spec()
        assert pkg.name == "microsoft-teams"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {
            "list_teams", "list_channels", "list_channel_messages", "post_message"
        }

    async def test_spec_list_teams_advertises_pagination(self) -> None:
        pkg = await MicrosoftTeamsConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_teams")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_client_secret_is_required_secret(self) -> None:
        pkg = await MicrosoftTeamsConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["client_secret"].type == "secret"
        assert by_name["client_secret"].required is True

    async def test_validate_requires_secret_ref(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await MicrosoftTeamsConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_tenant_and_client(self) -> None:
        with pytest.raises(ConfigError, match="tenant_id"):
            await MicrosoftTeamsConnector().validate(make_config(tenant_id=""))
        with pytest.raises(ConfigError, match="client_id"):
            await MicrosoftTeamsConnector().validate(make_config(client_id=""))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await MicrosoftTeamsConnector().validate(make_config(page_size=500))

    async def test_validate_accepts_good_config(self) -> None:
        await MicrosoftTeamsConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await MicrosoftTeamsConnector().discover(make_config())
        names = {o["name"] for o in cat["objects"]}
        assert names == {"Team", "Channel", "Message"}

    async def test_plan_channels_requires_team(self) -> None:
        with pytest.raises(ConfigError, match="team_id"):
            await MicrosoftTeamsConnector().plan(make_config(), "list_channels", {})

    async def test_plan_messages_requires_team_and_channel(self) -> None:
        with pytest.raises(ConfigError, match="team_id"):
            await MicrosoftTeamsConnector().plan(
                make_config(), "list_channel_messages", {}
            )
        with pytest.raises(ConfigError, match="channel_id"):
            await MicrosoftTeamsConnector().plan(
                make_config(), "list_channel_messages", {"team_id": "T1"}
            )

    async def test_plan_post_requires_text(self) -> None:
        with pytest.raises(ConfigError, match="text"):
            await MicrosoftTeamsConnector().plan(
                make_config(), "post_message", {"team_id": "T1", "channel_id": "C1"}
            )

    async def test_plan_uses_config_defaults(self) -> None:
        plan = await MicrosoftTeamsConnector().plan(
            make_config(default_team_id="T9", default_channel_id="C9"),
            "list_channel_messages",
            {},
        )
        assert plan.hints["team_id"] == "T9"
        assert plan.hints["channel_id"] == "C9"

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await MicrosoftTeamsConnector().plan(make_config(), "delete_team", {})

    async def test_health_healthy_and_unhealthy(self) -> None:
        ok = await MicrosoftTeamsConnector().health(make_config())
        assert ok.status is HealthStatus.HEALTHY
        bad = await MicrosoftTeamsConnector().health(make_config(page_size=0))
        assert bad.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (client-credentials token exchange)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_exchange_then_bearer_header(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _page([{"id": "T1"}]))])
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        await _drain(conn, make_context(), cfg, plan)
        # First POST is the OAuth token call (form data, client_credentials).
        token_call = http.post_calls[0]
        assert token_call["data"]["grant_type"] == "client_credentials"
        assert token_call["data"]["client_secret"] == "the-secret"
        # GETs then carry the bearer token.
        assert http.get_calls[0][2]["Authorization"] == "Bearer graph-token"

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _page([]))])
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_to_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads (@odata.nextLink pagination)
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_teams_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, _page([{"id": "T1"}], next_link="https://graph/next")),
                (200, _page([{"id": "T2"}])),
            ]
        )
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["T1", "T2"]
        assert http.get_calls[1][0] == "https://graph/next"

    async def test_list_channels_targets_team_path(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _page([{"id": "C1"}]))])
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {"team_id": "T5"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["C1"]
        assert "/teams/T5/channels" in http.get_calls[0][0]

    async def test_list_messages_targets_channel_path(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _page([{"id": "M1"}]))])
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "list_channel_messages", {"team_id": "T5", "channel_id": "C5"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["M1"]
        assert "/teams/T5/channels/C5/messages" in http.get_calls[0][0]

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, _page([{"id": f"T{i}"} for i in range(10)]))]
        )
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {"max_events": 4})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 4


# ---------------------------------------------------------------------------
# post_message (action lane)
# ---------------------------------------------------------------------------


class TestPostMessage:
    async def test_post_message_builds_graph_body(self) -> None:
        http = FakeHTTPClient(post_response=(201, {"id": "msg-77"}))
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "post_message", {"team_id": "T1", "channel_id": "C1", "text": "hi"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["id"] == "msg-77"
        # post_calls[0] is token; post_calls[1] is the message.
        msg_call = http.post_calls[1]
        assert msg_call["json"] == {"body": {"contentType": "text", "content": "hi"}}
        assert "/teams/T1/channels/C1/messages" in msg_call["url"]

    async def test_post_message_not_found_maps(self) -> None:
        http = FakeHTTPClient(post_response=(404, {}))
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "post_message", {"team_id": "T1", "channel_id": "Cbad", "text": "hi"}
        )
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
            (404, NotFoundError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_http_status_maps(self, status: int, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, _page([{"id": "T1", POISON_MARKER: True}]))]
        )
        conn = MicrosoftTeamsConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_teams", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

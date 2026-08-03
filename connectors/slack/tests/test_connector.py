"""Unit tests for SlackConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches Slack.
The 9-method contract is exercised by ``TestContract``; bearer auth, cursor
pagination, post_message, the dual (HTTP + ``ok``-body) error taxonomy, and the
poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_slack import (
    POISON_MARKER,
    HTTPResponse,
    SlackConnector,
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

_TOKEN_REF = "vault://kv/data/tenants/acme/slack#bot_token"


class FakeHTTPClient:
    """Deterministic Slack fake (ordered GET responses + one POST response)."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, dict[str, Any]] | None = None,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"ok": True, "ts": "1.2", "channel": "C1"})
        self.get_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.post_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self._idx = 0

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
            return HTTPResponse(200, {"ok": True})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.post_calls.append((url, dict(json or {}), dict(headers or {})))
        status, body = self._post_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"bot_token": SecretRef(uri=_TOKEN_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {}
    for key in ("base_url", "default_channel", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="slack",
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
        resolver.register(_TOKEN_REF, "xoxb-secret")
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
    conn: SlackConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _ok(list_key: str, items: list[dict[str, Any]], cursor: str = "") -> dict[str, Any]:
    return {
        "ok": True,
        list_key: items,
        "response_metadata": {"next_cursor": cursor},
    }


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(SlackConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await SlackConnector().spec()
        assert pkg.name == "slack"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {
            "list_channels", "list_users", "get_channel_history", "post_message"
        }

    async def test_spec_list_channels_advertises_pagination(self) -> None:
        pkg = await SlackConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_channels")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_bot_token_is_required_secret(self) -> None:
        pkg = await SlackConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["bot_token"].type == "secret"
        assert by_name["bot_token"].required is True

    async def test_validate_requires_bot_token_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="slack",
            connector_version="0.1.0",
            tenant="acme",
            values={},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="bot_token"):
            await SlackConnector().validate(cfg)

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await SlackConnector().validate(make_config(page_size=99999))

    async def test_validate_accepts_good_config(self) -> None:
        await SlackConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await SlackConnector().discover(make_config())
        names = {o["name"] for o in cat["objects"]}
        assert names == {"Channel", "User", "Message"}

    async def test_plan_history_requires_channel(self) -> None:
        with pytest.raises(ConfigError, match="channel"):
            await SlackConnector().plan(make_config(), "get_channel_history", {})

    async def test_plan_post_requires_channel_and_text(self) -> None:
        with pytest.raises(ConfigError, match="channel"):
            await SlackConnector().plan(make_config(), "post_message", {"text": "hi"})
        with pytest.raises(ConfigError, match="text"):
            await SlackConnector().plan(make_config(), "post_message", {"channel": "C1"})

    async def test_plan_history_uses_default_channel(self) -> None:
        plan = await SlackConnector().plan(
            make_config(default_channel="C9"), "get_channel_history", {}
        )
        assert plan.hints["channel"] == "C9"

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await SlackConnector().plan(make_config(), "delete_message", {})

    async def test_health_healthy_and_unhealthy(self) -> None:
        ok = await SlackConnector().health(make_config())
        assert ok.status is HealthStatus.HEALTHY
        bad = await SlackConnector().health(make_config(page_size=0))
        assert bad.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_token_header(self) -> None:
        http = FakeHTTPClient(get_responses=[_status_ok("channels")])
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.get_calls[0][2]["Authorization"] == "Bearer xoxb-secret"

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_responses=[_status_ok("channels")])
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


def _status_ok(list_key: str) -> tuple[int, dict[str, Any]]:
    return (200, _ok(list_key, [{"id": "X1"}]))


# ---------------------------------------------------------------------------
# Reads (cursor pagination)
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_channels_paginates_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, _ok("channels", [{"id": "C1"}], cursor="next123")),
                (200, _ok("channels", [{"id": "C2"}])),
            ]
        )
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["C1", "C2"]
        assert http.get_calls[1][1]["cursor"] == "next123"

    async def test_list_users_reads_members_key(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _ok("members", [{"id": "U1"}]))])
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_users", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["U1"]

    async def test_channel_history_sets_channel_param(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _ok("messages", [{"ts": "1.1"}]))])
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_channel_history", {"channel": "C7"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["ts"] for r in rows] == ["1.1"]
        assert http.get_calls[0][1]["channel"] == "C7"

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, _ok("channels", [{"id": f"C{i}"} for i in range(10)]))]
        )
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3


# ---------------------------------------------------------------------------
# post_message (action lane)
# ---------------------------------------------------------------------------


class TestPostMessage:
    async def test_post_message_builds_payload_and_returns_ts(self) -> None:
        http = FakeHTTPClient(
            post_response=(200, {"ok": True, "ts": "1700000000.0001", "channel": "C1"})
        )
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "post_message", {"channel": "C1", "text": "hi"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["ts"] == "1700000000.0001"
        url, payload, headers = http.post_calls[0]
        assert url.endswith("/chat.postMessage")
        assert payload == {"channel": "C1", "text": "hi"}
        assert headers["Authorization"] == "Bearer xoxb-secret"

    async def test_post_message_ok_false_maps_to_error(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"ok": False, "error": "channel_not_found"}))
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "post_message", {"channel": "Cbad", "text": "hi"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Error taxonomy (HTTP status + ok-body) + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    @pytest.mark.parametrize(
        ("status", "exc"),
        [(429, RateLimitedError), (401, AuthError), (503, TransientTargetError),
         (400, TerminalError)],
    )
    async def test_http_status_maps(self, status: int, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    @pytest.mark.parametrize(
        ("error", "exc"),
        [
            ("ratelimited", RateLimitedError),
            ("invalid_auth", AuthError),
            ("channel_not_found", NotFoundError),
            ("service_unavailable", TransientTargetError),
            ("something_weird", TerminalError),
        ],
    )
    async def test_ok_false_body_maps(self, error: str, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"ok": False, "error": error})])
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, _ok("channels", [{"id": "C1", POISON_MARKER: True}]))]
        )
        conn = SlackConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_channels", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

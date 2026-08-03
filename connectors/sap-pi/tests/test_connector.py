"""Unit tests for SapPiConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a PI/PO
domain. ``TestContract`` exercises the 9-method contract; Basic auth, cursor
pagination, get_message, the reprocess_message action lane (incl. the
destructive-action guardrail), the error taxonomy, and poison get their own
classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_sap_pi import POISON_MARKER, HTTPResponse, SapPiConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/sap-pi#password"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives reprocess."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (202, {"id": "reproc-1"})
        self.gets: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self._idx = 0

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.gets.append(
            {"url": url, "params": dict(params or {}), "headers": dict(headers or {})}
        )
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {})
        if self._idx >= len(self._get_responses):
            return HTTPResponse(200, {"messages": []})
        status, body = self._get_responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.posts.append({"url": url, "json": json, "headers": dict(headers or {})})
        status, body = self._post_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"password": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "base_url": "https://po.example.com",
        "username": "PI_MONITOR",
    }
    for key in (
        "base_url",
        "messages_path",
        "reprocess_path",
        "username",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="sap-pi",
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
        resolver.register(_SECRET_REF, "pi-pass")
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
    conn: SapPiConnector,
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
        assert isinstance(SapPiConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await SapPiConnector().spec()
        assert pkg.name == "sap-pi"
        assert {c.name for c in pkg.capabilities} == {
            "list_messages",
            "get_message",
            "reprocess_message",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await SapPiConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_messages"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await SapPiConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await SapPiConnector().validate(make_config(base_url="http://x"))

    async def test_validate_requires_username(self) -> None:
        with pytest.raises(ConfigError, match="username"):
            await SapPiConnector().validate(make_config(username=""))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await SapPiConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await SapPiConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await SapPiConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Message"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="message_id"):
            await SapPiConnector().plan(make_config(), "get_message", {})

    async def test_plan_reprocess_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="message_id"):
            await SapPiConnector().plan(make_config(), "reprocess_message", {})

    async def test_plan_reprocess_rejects_destructive_action(self) -> None:
        with pytest.raises(ConfigError, match="action"):
            await SapPiConnector().plan(
                make_config(),
                "reprocess_message",
                {"message_id": "m1", "action": "cancel"},
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await SapPiConnector().plan(make_config(), "delete_message", {})

    async def test_health(self) -> None:
        assert (await SapPiConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await SapPiConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_basic_auth_header(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"messages": [{"message_id": "m1"}]})])
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {})
        await _drain(conn, make_context(), cfg, plan)
        expected = base64.b64encode(b"PI_MONITOR:pi-pass").decode()
        assert http.gets[0]["headers"]["Authorization"] == f"Basic {expected}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_messages_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"messages": [{"message_id": "m1"}], "next_cursor": "c2"}),
                (200, {"messages": [{"message_id": "m2"}]}),
            ]
        )
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["message_id"] for r in rows] == ["m1", "m2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/mdt/messages")

    async def test_list_messages_passes_window_filters(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"messages": [{"message_id": "m1"}]})])
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "list_messages",
            {
                "status": "FAILED",
                "interface": "OrderCreate_Out",
                "from_time": "2026-07-01T00:00:00Z",
                "to_time": "2026-07-02T00:00:00Z",
            },
        )
        await _drain(conn, make_context(), cfg, plan)
        params = http.gets[0]["params"]
        assert params["status"] == "FAILED"
        assert params["interface"] == "OrderCreate_Out"
        assert params["from_time"] == "2026-07-01T00:00:00Z"
        assert params["to_time"] == "2026-07-02T00:00:00Z"

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "messages": [{"message_id": f"m{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_message(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"message_id": "m1", "status": "FAILED"})]
        )
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_message", {"message_id": "m1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["status"] == "FAILED"
        assert http.gets[0]["url"].endswith("/mdt/messages/m1")

    async def test_get_message_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_message", {"message_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (reprocess_message)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_reprocess_posts_resend(self) -> None:
        http = FakeHTTPClient(post_response=(202, {"id": "r-9", "state": "queued"}))
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "reprocess_message",
            {"message_id": "m1", "action": "resend", "note": "retry after fix"},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "reprocess"
        assert rows[0]["action"] == "resend"
        assert rows[0]["result"]["id"] == "r-9"
        assert http.posts[0]["url"].endswith("/mdt/messages/reprocess")
        assert http.posts[0]["json"]["message_id"] == "m1"
        assert http.posts[0]["json"]["action"] == "resend"

    async def test_reprocess_defaults_to_resend(self) -> None:
        http = FakeHTTPClient(post_response=(202, {"id": "r-1"}))
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "reprocess_message", {"message_id": "m1"})
        await _drain(conn, make_context(), cfg, plan)
        assert http.posts[0]["json"]["action"] == "resend"

    async def test_reprocess_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "reprocess_message", {"message_id": "m1"})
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
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"messages": [{"message_id": "m1", POISON_MARKER: True}]})
            ]
        )
        conn = SapPiConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_messages", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

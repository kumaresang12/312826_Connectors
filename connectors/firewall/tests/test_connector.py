"""Unit tests for FirewallConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a
firewall. ``TestContract`` exercises the 9-method contract; API-key auth, cursor
pagination, get_rule, list_objects, the set_rule_status action lane (incl. the
enabled/disabled guardrail), the error taxonomy, and poison get their own
classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_firewall import POISON_MARKER, FirewallConnector, HTTPResponse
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

_SECRET_REF = "vault://kv/data/tenants/acme/firewall#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives the rule toggle."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"state": "ok"})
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
            return HTTPResponse(200, {"data": []})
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
    return {"api_key": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": "https://fw.example.com"}
    for key in (
        "base_url",
        "rules_path",
        "objects_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="firewall",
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
        resolver.register(_SECRET_REF, "fw-key")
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
    conn: FirewallConnector,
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
        assert isinstance(FirewallConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await FirewallConnector().spec()
        assert pkg.name == "firewall"
        assert {c.name for c in pkg.capabilities} == {
            "list_rules",
            "get_rule",
            "list_objects",
            "set_rule_status",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await FirewallConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_rules")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await FirewallConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await FirewallConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await FirewallConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await FirewallConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await FirewallConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Rule", "AddressObject"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="rule_id"):
            await FirewallConnector().plan(make_config(), "get_rule", {})

    async def test_plan_set_status_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="rule_id"):
            await FirewallConnector().plan(make_config(), "set_rule_status", {})

    @pytest.mark.parametrize("bad_status", ["delete", "create", "allow-all", ""])
    async def test_plan_set_status_rejects_bad_verb(self, bad_status: str) -> None:
        with pytest.raises(ConfigError, match="status"):
            await FirewallConnector().plan(
                make_config(),
                "set_rule_status",
                {"rule_id": "r1", "status": bad_status},
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await FirewallConnector().plan(make_config(), "delete_rule", {})

    async def test_health(self) -> None:
        assert (await FirewallConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await FirewallConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "r1"}]})])
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer fw-key"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_rules_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"rules": [{"id": "r1"}], "next_cursor": "c2"}),
                (200, {"rules": [{"id": "r2"}]}),
            ]
        )
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["r1", "r2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/rules")

    async def test_list_objects(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"objects": [{"id": "o1"}]})])
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_objects", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["o1"]
        assert http.gets[0]["url"].endswith("/objects")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "data": [{"id": f"r{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_rule(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"id": "r1", "action": "deny"})]
        )
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_rule", {"rule_id": "r1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["action"] == "deny"
        assert http.gets[0]["url"].endswith("/rules/r1")

    async def test_get_rule_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_rule", {"rule_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (set_rule_status)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_set_rule_status_posts_payload(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"state": "enabled"}))
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "set_rule_status",
            {"rule_id": "r1", "status": "enabled", "note": "activate block"},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "set_rule_status"
        assert rows[0]["status"] == "enabled"
        assert http.posts[0]["url"].endswith("/rules/r1/status")
        assert http.posts[0]["json"]["status"] == "enabled"
        assert http.posts[0]["json"]["note"] == "activate block"

    async def test_set_rule_status_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "set_rule_status", {"rule_id": "r1", "status": "disabled"}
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
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "r1", POISON_MARKER: True}]})]
        )
        conn = FirewallConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_rules", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

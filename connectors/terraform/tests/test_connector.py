"""Unit tests for TerraformConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches an IaC
backend. ``TestContract`` exercises the 9-method contract; API-token auth,
cursor pagination, get_run, run filtering, the create_run action lane (incl. the
no-destroy guardrail), the error taxonomy, and poison get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_terraform import POISON_MARKER, HTTPResponse, TerraformConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/terraform#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives create_run."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (201, {"id": "run-1"})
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
    values: dict[str, Any] = {"base_url": "https://tfc.example.com"}
    for key in (
        "base_url",
        "workspaces_path",
        "runs_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="terraform",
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
        resolver.register(_SECRET_REF, "tf-token")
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
    conn: TerraformConnector,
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
        assert isinstance(TerraformConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await TerraformConnector().spec()
        assert pkg.name == "terraform"
        assert {c.name for c in pkg.capabilities} == {
            "list_workspaces",
            "list_runs",
            "get_run",
            "create_run",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await TerraformConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_workspaces"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await TerraformConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await TerraformConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await TerraformConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await TerraformConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await TerraformConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Workspace", "Run"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="run_id"):
            await TerraformConnector().plan(make_config(), "get_run", {})

    async def test_plan_create_run_requires_workspace(self) -> None:
        with pytest.raises(ConfigError, match="workspace_id"):
            await TerraformConnector().plan(make_config(), "create_run", {})

    @pytest.mark.parametrize(
        "destroy_input",
        [
            {"workspace_id": "ws1", "is_destroy": True},
            {"workspace_id": "ws1", "destroy": True},
            {"workspace_id": "ws1", "mode": "destroy"},
        ],
    )
    async def test_plan_create_run_rejects_destroy(
        self, destroy_input: dict[str, Any]
    ) -> None:
        with pytest.raises(ConfigError, match="destroy"):
            await TerraformConnector().plan(
                make_config(), "create_run", destroy_input
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await TerraformConnector().plan(make_config(), "destroy_run", {})

    async def test_health(self) -> None:
        assert (await TerraformConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await TerraformConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "ws1"}]})])
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer tf-token"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_workspaces_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"workspaces": [{"id": "ws1"}], "next_cursor": "c2"}),
                (200, {"workspaces": [{"id": "ws2"}]}),
            ]
        )
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["ws1", "ws2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/workspaces")

    async def test_list_runs_filters_by_workspace(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"runs": [{"id": "run1"}]})])
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_runs", {"workspace_id": "ws1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["run1"]
        assert http.gets[0]["params"]["workspace_id"] == "ws1"
        assert http.gets[0]["url"].endswith("/runs")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "data": [{"id": f"ws{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_run(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"id": "run1", "status": "applied"})]
        )
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_run", {"run_id": "run1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["status"] == "applied"
        assert http.gets[0]["url"].endswith("/runs/run1")

    async def test_get_run_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_run", {"run_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (create_run)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_create_run_defaults_plan_only_and_no_destroy(self) -> None:
        http = FakeHTTPClient(post_response=(201, {"id": "run-9", "status": "pending"}))
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "create_run", {"workspace_id": "ws1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "create_run"
        assert rows[0]["plan_only"] is True
        assert rows[0]["run"]["id"] == "run-9"
        assert http.posts[0]["url"].endswith("/runs")
        assert http.posts[0]["json"]["workspace_id"] == "ws1"
        assert http.posts[0]["json"]["plan_only"] is True
        assert http.posts[0]["json"]["is_destroy"] is False

    async def test_create_run_apply(self) -> None:
        http = FakeHTTPClient(post_response=(201, {"id": "run-10"}))
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "create_run",
            {"workspace_id": "ws1", "plan_only": False, "message": "deploy v2"},
        )
        await _drain(conn, make_context(), cfg, plan)
        assert http.posts[0]["json"]["plan_only"] is False
        assert http.posts[0]["json"]["message"] == "deploy v2"

    async def test_create_run_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "create_run", {"workspace_id": "ws1"})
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
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "ws1", POISON_MARKER: True}]})]
        )
        conn = TerraformConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_workspaces", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

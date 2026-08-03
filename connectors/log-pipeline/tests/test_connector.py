"""Unit tests for LogPipelineConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a log
backend. ``TestContract`` exercises the 9-method contract; API-key auth, cursor
pagination, time-window filters, list_sources, the error taxonomy, and the
poison path get their own classes. The connector is read-only, so there is no
action lane to test.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_log_pipeline import (
    POISON_MARKER,
    HTTPResponse,
    LogPipelineConnector,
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

_SECRET_REF = "vault://kv/data/tenants/acme/log-pipeline#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self.gets: list[dict[str, Any]] = []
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
            return HTTPResponse(200, {"results": []})
        status, body = self._get_responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"api_key": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": "https://logs.example.com"}
    for key in (
        "base_url",
        "search_path",
        "sources_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="log-pipeline",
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
        resolver.register(_SECRET_REF, "log-key")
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
    conn: LogPipelineConnector,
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
        assert isinstance(LogPipelineConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await LogPipelineConnector().spec()
        assert pkg.name == "log-pipeline"
        assert {c.name for c in pkg.capabilities} == {"search_logs", "list_sources"}

    async def test_spec_search_paginates(self) -> None:
        pkg = await LogPipelineConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "search_logs"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await LogPipelineConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await LogPipelineConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await LogPipelineConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await LogPipelineConnector().validate(make_config(page_size=500))

    async def test_discover_objects(self) -> None:
        cat = await LogPipelineConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"LogEvent", "Source"}

    async def test_plan_search_requires_query(self) -> None:
        with pytest.raises(ConfigError, match="query"):
            await LogPipelineConnector().plan(make_config(), "search_logs", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await LogPipelineConnector().plan(make_config(), "delete_logs", {})

    async def test_health(self) -> None:
        assert (await LogPipelineConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await LogPipelineConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": [{"id": "e1"}]})])
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "error"})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer log-key"

    async def test_custom_header_and_prefix(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": [{"id": "e1"}]})])
        conn = LogPipelineConnector(http=http)
        cfg = make_config(api_key_header="X-API-Key", api_key_prefix="")
        plan = await conn.plan(cfg, "search_logs", {"query": "error"})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["X-API-Key"] == "log-key"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "error"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_search_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"results": [{"id": "e1"}], "next_cursor": "c2"}),
                (200, {"results": [{"id": "e2"}]}),
            ]
        )
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "status:500"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["e1", "e2"]
        assert http.gets[0]["params"]["query"] == "status:500"
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/search")

    async def test_search_passes_window_and_source(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": [{"id": "e1"}]})])
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "search_logs",
            {
                "query": "error",
                "source": "app-prod",
                "from_time": "2026-07-01T00:00:00Z",
                "to_time": "2026-07-01T01:00:00Z",
            },
        )
        await _drain(conn, make_context(), cfg, plan)
        params = http.gets[0]["params"]
        assert params["source"] == "app-prod"
        assert params["from"] == "2026-07-01T00:00:00Z"
        assert params["to"] == "2026-07-01T01:00:00Z"

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "results": [{"id": f"e{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "x", "max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_list_sources(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"sources": [{"name": "app"}, {"name": "sys"}]})]
        )
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_sources", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["name"] for r in rows] == ["app", "sys"]
        assert http.gets[0]["url"].endswith("/sources")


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
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "x"})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"results": [{"id": "e1", POISON_MARKER: True}]})]
        )
        conn = LogPipelineConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "search_logs", {"query": "x"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

"""Unit tests for RpaConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches an
Orchestrator. ``TestContract`` exercises the 9-method contract; OAuth2
client-credentials (form-post token exchange), offset pagination, the start_job
action lane, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_rpa import POISON_MARKER, HTTPResponse, RpaConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/rpa#client_secret"
_TOKEN = "rpa-token-xyz"


class FakeHTTPClient:
    """Deterministic fake. First POST = token; GET = reads; later POST = start."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        start_response: tuple[int, Any] | None = None,
        token_status: int = 200,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._start_response = start_response or (201, {"id": "job-1", "state": "queued"})
        self._token_status = token_status
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []
        self._idx = 0
        self._token_issued = False

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.posts.append(
            {"url": url, "data": data, "json": json, "headers": dict(headers or {})}
        )
        if not self._token_issued and data is not None and json is None:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, {"access_token": _TOKEN, "token_type": "bearer"})
        status, body = self._start_response
        return HTTPResponse(status, body)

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


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "base_url": "https://rpa.example.com",
        "token_url": "https://rpa.example.com/oauth/token",
        "client_id": "cid-1",
    }
    for key in (
        "base_url",
        "token_url",
        "client_id",
        "scope",
        "processes_path",
        "jobs_path",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="rpa",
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
    conn: RpaConnector,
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
        assert isinstance(RpaConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await RpaConnector().spec()
        assert pkg.name == "rpa"
        assert {c.name for c in pkg.capabilities} == {
            "list_processes", "list_jobs", "start_job"
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await RpaConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_jobs")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await RpaConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_client_id(self) -> None:
        with pytest.raises(ConfigError, match="client_id"):
            await RpaConnector().validate(make_config(client_id=""))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await RpaConnector().validate(make_config(base_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await RpaConnector().validate(make_config(scope="orchestrator", page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await RpaConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Process", "Job"}

    async def test_plan_start_requires_process_id(self) -> None:
        with pytest.raises(ConfigError, match="process_id"):
            await RpaConnector().plan(make_config(), "start_job", {})

    async def test_plan_start_rejects_bad_inputs(self) -> None:
        with pytest.raises(ConfigError, match="inputs"):
            await RpaConnector().plan(
                make_config(), "start_job", {"process_id": "p1", "inputs": "nope"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await RpaConnector().plan(make_config(), "stop_all", {})

    async def test_health(self) -> None:
        assert (await RpaConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await RpaConnector().health(make_config(client_id=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_form_post_and_bearer_on_calls(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "p1"}]})])
        conn = RpaConnector(http=http)
        cfg = make_config(scope="orchestrator")
        plan = await conn.plan(cfg, "list_processes", {})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.posts[0]
        assert token_call["url"].endswith("/oauth/token")
        assert token_call["data"]["grant_type"] == "client_credentials"
        assert token_call["data"]["client_secret"] == "shhh"
        assert token_call["data"]["scope"] == "orchestrator"
        assert http.gets[0]["headers"]["Authorization"] == f"Bearer {_TOKEN}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_processes", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_processes", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_processes_offset_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": "p1"}, {"id": "p2"}], "total": 3}),
                (200, {"data": [{"id": "p3"}], "total": 3}),
            ]
        )
        conn = RpaConnector(http=http)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "list_processes", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["p1", "p2", "p3"]
        assert http.gets[1]["params"]["offset"] == 2

    async def test_list_jobs_filters_by_state(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"jobs": [{"id": "j1"}]})])
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {"state": "Running"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["j1"]
        assert http.gets[0]["params"]["state"] == "Running"
        assert http.gets[0]["url"].endswith("/jobs")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": f"p{i}"} for i in range(100)], "total": 500})
            ]
        )
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_processes", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3


# ---------------------------------------------------------------------------
# Action (start_job)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_start_job_posts(self) -> None:
        http = FakeHTTPClient(start_response=(201, {"id": "job-9", "state": "queued"}))
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "start_job", {"process_id": "p1", "inputs": {"x": 1}}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "start_job"
        assert rows[0]["job"]["id"] == "job-9"
        # posts[0] is the token exchange; posts[1] is the dispatch.
        assert http.posts[1]["url"].endswith("/jobs")
        assert http.posts[1]["json"]["process_id"] == "p1"
        assert http.posts[1]["json"]["inputs"] == {"x": 1}

    async def test_start_job_server_error_transient(self) -> None:
        http = FakeHTTPClient(start_response=(503, {}))
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "start_job", {"process_id": "p1"})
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
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_processes", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "p1", POISON_MARKER: True}]})]
        )
        conn = RpaConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_processes", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

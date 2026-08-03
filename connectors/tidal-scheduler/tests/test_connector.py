"""Unit tests for TidalSchedulerConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches the
scheduler. The 9-method contract is exercised by ``TestContract``; Basic-auth
header construction, page-number pagination over a flexible envelope, get_job,
rerun_job, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_tidal_scheduler import (
    POISON_MARKER,
    HTTPResponse,
    TidalSchedulerConnector,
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

_BASE = "https://scheduler.example/api"
_PW_REF = "vault://kv/data/tenants/acme/tidal#password"


class FakeHTTPClient:
    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, dict[str, Any]] | None = None,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"rerun": True})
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
            return HTTPResponse(200, {"data": []})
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
    return {"password": SecretRef(uri=_PW_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": _BASE, "username": "svc"}
    for key in ("base_url", "username", "jobs_path", "jobruns_path", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="tidal-scheduler",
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
        resolver.register(_PW_REF, "s3cr3t")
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
    conn: TidalSchedulerConnector,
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
        assert isinstance(TidalSchedulerConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await TidalSchedulerConnector().spec()
        assert pkg.name == "tidal-scheduler"
        assert {c.name for c in pkg.capabilities} == {
            "list_jobs", "list_job_runs", "get_job", "rerun_job"
        }

    async def test_spec_list_jobs_paginates(self) -> None:
        pkg = await TidalSchedulerConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_jobs")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_password(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await TidalSchedulerConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_username(self) -> None:
        with pytest.raises(ConfigError, match="username"):
            await TidalSchedulerConnector().validate(make_config(username=""))

    async def test_validate_requires_https(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await TidalSchedulerConnector().validate(make_config(base_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await TidalSchedulerConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await TidalSchedulerConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Job", "JobRun"}

    async def test_plan_get_job_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="job_id"):
            await TidalSchedulerConnector().plan(make_config(), "get_job", {})

    async def test_plan_rerun_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="job_id"):
            await TidalSchedulerConnector().plan(make_config(), "rerun_job", {})

    async def test_plan_job_runs_allows_no_job_id(self) -> None:
        plan = await TidalSchedulerConnector().plan(make_config(), "list_job_runs", {})
        assert plan.hints["job_id"] is None

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await TidalSchedulerConnector().plan(make_config(), "delete_job", {})

    async def test_health(self) -> None:
        assert (await TidalSchedulerConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await TidalSchedulerConnector().health(make_config(username=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_basic_auth_header(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "j1"}]})])
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {})
        await _drain(conn, make_context(), cfg, plan)
        expected = base64.b64encode(b"svc:s3cr3t").decode()
        assert http.get_calls[0][2]["Authorization"] == f"Basic {expected}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": []})])
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_jobs_page_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"jobs": [{"id": f"j{i}"} for i in range(100)]}),
                (200, {"jobs": [{"id": "j100"}]}),
            ]
        )
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 101
        assert http.get_calls[1][1]["page"] == 2

    async def test_list_job_runs_filters_job_id(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"jobruns": [{"id": "r1"}]})])
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_job_runs", {"job_id": "j5"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["r1"]
        assert http.get_calls[0][1]["jobId"] == "j5"

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"jobs": [{"id": f"j{i}"} for i in range(100)]})]
        )
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {"max_events": 7})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 7

    async def test_get_job_returns_body(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "j9", "state": "SCHEDULED"})])
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_job", {"job_id": "j9"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["state"] == "SCHEDULED"

    async def test_get_job_empty_is_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_job", {"job_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# rerun_job (action)
# ---------------------------------------------------------------------------


class TestRerun:
    async def test_rerun_posts_to_job_path(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"runId": "r99"}))
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "rerun_job", {"job_id": "j1", "parameters": {"D": "2026"}}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        url, payload, _ = http.post_calls[0]
        assert url.endswith("/jobs/j1/rerun")
        assert payload == {"parameters": {"D": "2026"}}

    async def test_rerun_not_found_maps(self) -> None:
        http = FakeHTTPClient(post_response=(404, {}))
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "rerun_job", {"job_id": "bad"})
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
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"jobs": [{"id": "j1", POISON_MARKER: True}]})]
        )
        conn = TidalSchedulerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_jobs", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

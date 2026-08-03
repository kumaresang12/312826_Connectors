"""Unit tests for BackupConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a backup
server. ``TestContract`` exercises the 9-method contract; API-key auth, cursor
pagination, get_backup_job, restore-point filtering, the trigger_restore_test
action lane, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_backup import POISON_MARKER, BackupConnector, HTTPResponse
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

_SECRET_REF = "vault://kv/data/tenants/acme/backup#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives restore-test."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (202, {"id": "test-job-1"})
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
    values: dict[str, Any] = {"base_url": "https://backup.example.com"}
    for key in (
        "base_url",
        "jobs_path",
        "restore_points_path",
        "restore_tests_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="backup",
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
        resolver.register(_SECRET_REF, "bk-key")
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
    conn: BackupConnector,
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
        assert isinstance(BackupConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await BackupConnector().spec()
        assert pkg.name == "backup"
        assert {c.name for c in pkg.capabilities} == {
            "list_backup_jobs",
            "get_backup_job",
            "list_restore_points",
            "trigger_restore_test",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await BackupConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_backup_jobs"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await BackupConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await BackupConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await BackupConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await BackupConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await BackupConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"BackupJob", "RestorePoint"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="backup_job_id"):
            await BackupConnector().plan(make_config(), "get_backup_job", {})

    async def test_plan_restore_test_requires_rp(self) -> None:
        with pytest.raises(ConfigError, match="restore_point_id"):
            await BackupConnector().plan(make_config(), "trigger_restore_test", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await BackupConnector().plan(make_config(), "delete_backup", {})

    async def test_health(self) -> None:
        assert (await BackupConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await BackupConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "j1"}]})])
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer bk-key"

    async def test_custom_header_and_prefix(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "j1"}]})])
        conn = BackupConnector(http=http)
        cfg = make_config(api_key_header="X-API-Key", api_key_prefix="")
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["X-API-Key"] == "bk-key"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_jobs_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"jobs": [{"id": "j1"}], "next_cursor": "c2"}),
                (200, {"jobs": [{"id": "j2"}]}),
            ]
        )
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["j1", "j2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/backup/jobs")

    async def test_list_restore_points_filters_by_job(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"restore_points": [{"id": "rp1"}]})]
        )
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "list_restore_points", {"backup_job_id": "j1"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["rp1"]
        assert http.gets[0]["params"]["backup_job_id"] == "j1"
        assert http.gets[0]["url"].endswith("/restore-points")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": f"j{i}"} for i in range(100)], "next_cursor": "c"})
            ]
        )
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_backup_job(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"id": "j1", "name": "nightly"})]
        )
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_backup_job", {"backup_job_id": "j1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["name"] == "nightly"
        assert http.gets[0]["url"].endswith("/backup/jobs/j1")

    async def test_get_backup_job_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_backup_job", {"backup_job_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (trigger_restore_test)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_trigger_restore_test_posts_verify(self) -> None:
        http = FakeHTTPClient(post_response=(202, {"id": "verify-1", "state": "queued"}))
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "trigger_restore_test",
            {"restore_point_id": "rp1", "target": "sandbox", "note": "quarterly DR"},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "restore_test"
        assert rows[0]["job"]["id"] == "verify-1"
        assert http.posts[0]["url"].endswith("/restore-tests")
        assert http.posts[0]["json"]["mode"] == "verify"
        assert http.posts[0]["json"]["restore_point_id"] == "rp1"
        assert http.posts[0]["json"]["target"] == "sandbox"

    async def test_trigger_restore_test_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "trigger_restore_test", {"restore_point_id": "rp1"}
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
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "j1", POISON_MARKER: True}]})]
        )
        conn = BackupConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_backup_jobs", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

"""Unit tests for SoftwareDistConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a
distribution point. ``TestContract`` exercises the 9-method contract; API-key
auth, cursor pagination, get_package, deployment filtering, the deploy_package
action lane, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_software_dist import (
    POISON_MARKER,
    HTTPResponse,
    SoftwareDistConnector,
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

_SECRET_REF = "vault://kv/data/tenants/acme/software-dist#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives deploy."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (202, {"id": "dep-1"})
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
    values: dict[str, Any] = {"base_url": "https://swdist.example.com"}
    for key in (
        "base_url",
        "packages_path",
        "deployments_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="software-dist",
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
        resolver.register(_SECRET_REF, "sd-key")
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
    conn: SoftwareDistConnector,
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
        assert isinstance(SoftwareDistConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await SoftwareDistConnector().spec()
        assert pkg.name == "software-dist"
        assert {c.name for c in pkg.capabilities} == {
            "list_packages",
            "get_package",
            "list_deployments",
            "deploy_package",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await SoftwareDistConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_packages"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await SoftwareDistConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await SoftwareDistConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await SoftwareDistConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await SoftwareDistConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await SoftwareDistConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Package", "Deployment"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="package_id"):
            await SoftwareDistConnector().plan(make_config(), "get_package", {})

    async def test_plan_deploy_requires_package_id(self) -> None:
        with pytest.raises(ConfigError, match="package_id"):
            await SoftwareDistConnector().plan(make_config(), "deploy_package", {})

    async def test_plan_deploy_requires_target(self) -> None:
        with pytest.raises(ConfigError, match="target"):
            await SoftwareDistConnector().plan(
                make_config(), "deploy_package", {"package_id": "p1"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await SoftwareDistConnector().plan(make_config(), "uninstall_package", {})

    async def test_health(self) -> None:
        assert (await SoftwareDistConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await SoftwareDistConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "p1"}]})])
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer sd-key"

    async def test_custom_header_and_prefix(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "p1"}]})])
        conn = SoftwareDistConnector(http=http)
        cfg = make_config(api_key_header="X-API-Key", api_key_prefix="")
        plan = await conn.plan(cfg, "list_packages", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["X-API-Key"] == "sd-key"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_packages_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"packages": [{"id": "p1"}], "next_cursor": "c2"}),
                (200, {"packages": [{"id": "p2"}]}),
            ]
        )
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["p1", "p2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/packages")

    async def test_list_deployments_filters_by_package(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"deployments": [{"id": "d1"}]})]
        )
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_deployments", {"package_id": "p1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["d1"]
        assert http.gets[0]["params"]["package_id"] == "p1"
        assert http.gets[0]["url"].endswith("/deployments")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "data": [{"id": f"p{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_package(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"id": "p1", "name": "7-Zip 23.01"})]
        )
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_package", {"package_id": "p1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["name"] == "7-Zip 23.01"
        assert http.gets[0]["url"].endswith("/packages/p1")

    async def test_get_package_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_package", {"package_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (deploy_package)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_deploy_package_posts_payload(self) -> None:
        http = FakeHTTPClient(post_response=(202, {"id": "dep-9", "state": "queued"}))
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "deploy_package",
            {
                "package_id": "p1",
                "target": "All-Workstations",
                "schedule": "2026-08-01T09:00:00Z",
                "purpose": "required",
            },
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "deploy"
        assert rows[0]["deployment"]["id"] == "dep-9"
        assert http.posts[0]["url"].endswith("/deployments")
        assert http.posts[0]["json"]["package_id"] == "p1"
        assert http.posts[0]["json"]["target"] == "All-Workstations"
        assert http.posts[0]["json"]["schedule"] == "2026-08-01T09:00:00Z"
        assert http.posts[0]["json"]["purpose"] == "required"

    async def test_deploy_package_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "deploy_package", {"package_id": "p1", "target": "grp"}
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
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "p1", POISON_MARKER: True}]})]
        )
        conn = SoftwareDistConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_packages", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

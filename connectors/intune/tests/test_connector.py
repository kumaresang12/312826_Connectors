"""Unit tests for IntuneConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches Graph.
The 9-method contract is exercised by ``TestContract``; Entra client-credentials
token exchange, @odata.nextLink pagination, get_managed_device, the sync_device
action lane, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_intune import POISON_MARKER, HTTPResponse, IntuneConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/intune#client_secret"
_TOKEN = "graph-token-abc"


class FakeHTTPClient:
    """Deterministic fake. First POST = token; subsequent GET/POST = Graph."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        action_response: tuple[int, Any] | None = None,
        token_status: int = 200,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._action_response = action_response or (204, {})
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
        if not self._token_issued:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, {"access_token": _TOKEN, "token_type": "Bearer"})
        status, body = self._action_response
        return HTTPResponse(status, body)

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.gets.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {})
        if self._idx >= len(self._get_responses):
            return HTTPResponse(200, {"value": []})
        status, body = self._get_responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"tenant_id": "contoso.onmicrosoft.com", "client_id": "cid-1"}
    for key in (
        "tenant_id", "client_id", "graph_base_url", "login_base_url",
        "device_select", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="intune",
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
    conn: IntuneConnector,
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
        assert isinstance(IntuneConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await IntuneConnector().spec()
        assert pkg.name == "intune"
        assert {c.name for c in pkg.capabilities} == {
            "list_managed_devices", "list_compliance_policies",
            "get_managed_device", "sync_device",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await IntuneConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_managed_devices"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await IntuneConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_tenant(self) -> None:
        with pytest.raises(ConfigError, match="tenant_id"):
            await IntuneConnector().validate(make_config(tenant_id=""))

    async def test_validate_rejects_http_graph(self) -> None:
        with pytest.raises(ConfigError, match="graph_base_url"):
            await IntuneConnector().validate(make_config(graph_base_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await IntuneConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await IntuneConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {
            "ManagedDevice", "CompliancePolicy"
        }

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await IntuneConnector().plan(make_config(), "get_managed_device", {})

    async def test_plan_sync_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await IntuneConnector().plan(make_config(), "sync_device", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await IntuneConnector().plan(make_config(), "wipe_device", {})

    async def test_health(self) -> None:
        assert (await IntuneConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await IntuneConnector().health(make_config(tenant_id=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_then_bearer_on_calls(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": [{"id": "d1"}]})])
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.posts[0]
        assert token_call["url"].endswith(
            "/contoso.onmicrosoft.com/oauth2/v2.0/token"
        )
        assert token_call["data"]["grant_type"] == "client_credentials"
        assert http.gets[0]["headers"]["Authorization"] == f"Bearer {_TOKEN}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_devices_paginate_nextlink(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [{"id": "d1"}], "@odata.nextLink": "https://g/next"}),
                (200, {"value": [{"id": "d2"}]}),
            ]
        )
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["d1", "d2"]
        assert http.gets[1]["url"] == "https://g/next"

    async def test_devices_send_select(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": [{"id": "d1"}]})])
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        await _drain(conn, make_context(), cfg, plan)
        assert "$select" in http.gets[0]["params"]

    async def test_compliance_policies_no_select(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": [{"id": "p1"}]})])
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_compliance_policies", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["p1"]
        assert "$select" not in http.gets[0]["params"]
        assert http.gets[0]["url"].endswith(
            "/deviceManagement/deviceCompliancePolicies"
        )

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [{"id": f"d{i}"} for i in range(50)],
                       "@odata.nextLink": "https://g/n"})
            ]
        )
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_device(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "d1", "deviceName": "LT-01"})])
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_managed_device", {"device_id": "d1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["deviceName"] == "LT-01"

    async def test_get_device_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_managed_device", {"device_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (sync_device)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_sync_device_posts_to_sync_path(self) -> None:
        http = FakeHTTPClient(action_response=(204, {}))
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_device", {"device_id": "d1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["action"] == "sync"
        # posts[0] is the token, posts[1] the syncDevice action
        assert http.posts[1]["url"].endswith(
            "/deviceManagement/managedDevices/d1/syncDevice"
        )

    async def test_sync_device_server_error_transient(self) -> None:
        http = FakeHTTPClient(action_response=(503, {}))
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_device", {"device_id": "d1"})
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
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"value": [{"id": "d1", POISON_MARKER: True}]})]
        )
        conn = IntuneConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_managed_devices", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

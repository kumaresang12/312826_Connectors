"""Unit tests for NetworkControllerConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a
controller. ``TestContract`` exercises the 9-method contract; API-key auth,
cursor pagination, get_device, list_interfaces, the set_interface_admin_state
action lane (incl. the up/down guardrail), the error taxonomy, and poison get
their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_network_controller import (
    POISON_MARKER,
    HTTPResponse,
    NetworkControllerConnector,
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

_SECRET_REF = "vault://kv/data/tenants/acme/network-controller#api_key"


class FakeHTTPClient:
    """Deterministic fake: GET drives read pages; POST drives the port toggle."""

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
    values: dict[str, Any] = {"base_url": "https://netctl.example.com"}
    for key in (
        "base_url",
        "devices_path",
        "api_key_header",
        "api_key_prefix",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="network-controller",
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
        resolver.register(_SECRET_REF, "nc-key")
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
    conn: NetworkControllerConnector,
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
        assert isinstance(NetworkControllerConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await NetworkControllerConnector().spec()
        assert pkg.name == "network-controller"
        assert {c.name for c in pkg.capabilities} == {
            "list_devices",
            "get_device",
            "list_interfaces",
            "set_interface_admin_state",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await NetworkControllerConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_devices"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await NetworkControllerConnector().validate(make_config(secret_refs={}))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await NetworkControllerConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await NetworkControllerConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await NetworkControllerConnector().validate(make_config(page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await NetworkControllerConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Device", "Interface"}

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await NetworkControllerConnector().plan(make_config(), "get_device", {})

    async def test_plan_list_interfaces_requires_device(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await NetworkControllerConnector().plan(
                make_config(), "list_interfaces", {}
            )

    async def test_plan_admin_state_requires_interface(self) -> None:
        with pytest.raises(ConfigError, match="interface"):
            await NetworkControllerConnector().plan(
                make_config(),
                "set_interface_admin_state",
                {"device_id": "d1", "admin_state": "up"},
            )

    @pytest.mark.parametrize("bad_state", ["reboot", "reload", "erase", ""])
    async def test_plan_admin_state_rejects_bad_verb(self, bad_state: str) -> None:
        with pytest.raises(ConfigError, match="admin_state"):
            await NetworkControllerConnector().plan(
                make_config(),
                "set_interface_admin_state",
                {"device_id": "d1", "interface": "Gi0/1", "admin_state": bad_state},
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await NetworkControllerConnector().plan(make_config(), "reboot_device", {})

    async def test_health(self) -> None:
        assert (await NetworkControllerConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await NetworkControllerConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_bearer_header_default(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "d1"}]})])
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer nc-key"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_devices_follows_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"devices": [{"id": "d1"}], "next_cursor": "c2"}),
                (200, {"devices": [{"id": "d2"}]}),
            ]
        )
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["d1", "d2"]
        assert http.gets[1]["params"]["cursor"] == "c2"
        assert http.gets[0]["url"].endswith("/devices")

    async def test_list_interfaces(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"interfaces": [{"name": "Gi0/1"}]})]
        )
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_interfaces", {"device_id": "d1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["name"] for r in rows] == ["Gi0/1"]
        assert http.gets[0]["url"].endswith("/devices/d1/interfaces")

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "data": [{"id": f"d{i}"} for i in range(100)],
                        "next_cursor": "c",
                    },
                )
            ]
        )
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_device(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"id": "d1", "hostname": "core-sw-1"})]
        )
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_device", {"device_id": "d1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["hostname"] == "core-sw-1"
        assert http.gets[0]["url"].endswith("/devices/d1")

    async def test_get_device_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_device", {"device_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (set_interface_admin_state)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_set_admin_state_posts_payload(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"state": "down"}))
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "set_interface_admin_state",
            {
                "device_id": "d1",
                "interface": "Gi0/1",
                "admin_state": "down",
                "note": "isolate compromised port",
            },
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["operation"] == "set_interface_admin_state"
        assert rows[0]["admin_state"] == "down"
        assert http.posts[0]["url"].endswith("/devices/d1/interfaces/Gi0/1/admin-state")
        assert http.posts[0]["json"]["admin_state"] == "down"
        assert http.posts[0]["json"]["note"] == "isolate compromised port"

    async def test_set_admin_state_server_error_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "set_interface_admin_state",
            {"device_id": "d1", "interface": "Gi0/1", "admin_state": "up"},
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
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "d1", POISON_MARKER: True}]})]
        )
        conn = NetworkControllerConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

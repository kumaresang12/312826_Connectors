"""Unit tests for MdmConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches an MDM
server. ``TestContract`` exercises the 9-method contract; OAuth2
client-credentials (form-post token exchange), offset pagination, get_device,
the send_device_command action lane (including the destructive-command
guardrail), the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_mdm import POISON_MARKER, HTTPResponse, MdmConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/mdm#client_secret"
_TOKEN = "mdm-token-xyz"


class FakeHTTPClient:
    """Deterministic fake. First POST = token; GET = reads; later POST = command."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        command_response: tuple[int, Any] | None = None,
        token_status: int = 200,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._command_response = command_response or (200, {"status": "queued"})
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
        # The token exchange is the first POST (has form data, no json body).
        if not self._token_issued and data is not None and json is None:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, {"access_token": _TOKEN, "token_type": "bearer"})
        status, body = self._command_response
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
        "base_url": "https://mdm.example.com",
        "token_url": "https://mdm.example.com/oauth/token",
        "client_id": "cid-1",
    }
    for key in (
        "base_url",
        "token_url",
        "client_id",
        "scope",
        "devices_path",
        "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="mdm",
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
    conn: MdmConnector,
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
        assert isinstance(MdmConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await MdmConnector().spec()
        assert pkg.name == "mdm"
        assert {c.name for c in pkg.capabilities} == {
            "list_devices", "get_device", "send_device_command"
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await MdmConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_devices")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await MdmConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_client_id(self) -> None:
        with pytest.raises(ConfigError, match="client_id"):
            await MdmConnector().validate(make_config(client_id=""))

    async def test_validate_rejects_http_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await MdmConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_http_token_url(self) -> None:
        with pytest.raises(ConfigError, match="token_url"):
            await MdmConnector().validate(make_config(token_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await MdmConnector().validate(make_config(scope="devices.read", page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await MdmConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "Device"

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await MdmConnector().plan(make_config(), "get_device", {})

    async def test_plan_command_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="device_id"):
            await MdmConnector().plan(
                make_config(), "send_device_command", {"command": "LOCK"}
            )

    async def test_plan_command_rejects_wipe(self) -> None:
        with pytest.raises(ConfigError, match="destructive"):
            await MdmConnector().plan(
                make_config(),
                "send_device_command",
                {"device_id": "d1", "command": "wipe"},
            )

    async def test_plan_command_rejects_unknown(self) -> None:
        with pytest.raises(ConfigError, match="command must be one of"):
            await MdmConnector().plan(
                make_config(),
                "send_device_command",
                {"device_id": "d1", "command": "DANCE"},
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await MdmConnector().plan(make_config(), "wipe_fleet", {})

    async def test_health(self) -> None:
        assert (await MdmConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await MdmConnector().health(make_config(client_id=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (client-credentials)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_form_post_and_bearer_on_calls(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "d1"}]})])
        conn = MdmConnector(http=http)
        cfg = make_config(scope="devices.read")
        plan = await conn.plan(cfg, "list_devices", {})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.posts[0]
        assert token_call["url"].endswith("/oauth/token")
        assert token_call["data"]["grant_type"] == "client_credentials"
        assert token_call["data"]["client_id"] == "cid-1"
        assert token_call["data"]["client_secret"] == "shhh"
        assert token_call["data"]["scope"] == "devices.read"
        assert http.gets[0]["headers"]["Authorization"] == f"Bearer {_TOKEN}"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_devices_offset_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": "d1"}, {"id": "d2"}], "total": 3}),
                (200, {"data": [{"id": "d3"}], "total": 3}),
            ]
        )
        conn = MdmConnector(http=http)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "list_devices", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["d1", "d2", "d3"]
        assert http.gets[1]["params"]["offset"] == 2

    async def test_list_devices_short_page_terminates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"devices": [{"id": "d1"}]})]
        )
        conn = MdmConnector(http=http)
        cfg = make_config(page_size=100)
        plan = await conn.plan(cfg, "list_devices", {"platform": "ios"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["d1"]
        assert http.gets[0]["params"]["platform"] == "ios"

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": f"d{i}"} for i in range(100)], "total": 500})
            ]
        )
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_device(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "d1", "name": "iPhone"})])
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_device", {"device_id": "d1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["name"] == "iPhone"
        assert http.gets[0]["url"].endswith("/devices/d1")

    async def test_get_device_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_device", {"device_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (send_device_command)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_send_command_posts(self) -> None:
        http = FakeHTTPClient(command_response=(200, {"status": "queued"}))
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "send_device_command", {"device_id": "d1", "command": "lock"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["command"] == "LOCK"
        # posts[0] is the token exchange; posts[1] is the command.
        assert http.posts[1]["url"].endswith("/devices/d1/commands")
        assert http.posts[1]["json"] == {"command": "LOCK"}

    async def test_send_command_server_error_transient(self) -> None:
        http = FakeHTTPClient(command_response=(503, {}))
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "send_device_command", {"device_id": "d1", "command": "SYNC"}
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
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "d1", POISON_MARKER: True}]})]
        )
        conn = MdmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_devices", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

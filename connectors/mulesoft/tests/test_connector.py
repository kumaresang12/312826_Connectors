"""Unit tests for MuleSoftConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
Anypoint. The 9-method contract is exercised by ``TestContract``; the
client-credentials token exchange, limit/offset pagination over a flexible
envelope, get_application, trigger_flow, the error taxonomy, and the poison
path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_mulesoft import (
    POISON_MARKER,
    HTTPResponse,
    MuleSoftConnector,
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

_SECRET_REF = "vault://kv/data/tenants/acme/mulesoft#client_secret"
_TOKEN = {"access_token": "anypoint-token", "token_type": "bearer", "expires_in": 3600}


class FakeHTTPClient:
    """Deterministic Anypoint fake. First POST = OAuth token exchange."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, dict[str, Any]] | None = None,
        token_status: int = 200,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"triggered": True})
        self._token_status = token_status
        self.get_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.post_calls: list[dict[str, Any]] = []
        self._idx = 0
        self._token_issued = False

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
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.post_calls.append(
            {"url": url, "headers": dict(headers or {}), "data": data, "json": json}
        )
        if not self._token_issued:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, dict(_TOKEN))
        status, body = self._post_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"client_id": "app-1"}
    for key in (
        "base_url", "token_url", "client_id",
        "applications_path", "apis_path", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="mulesoft",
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
        resolver.register(_SECRET_REF, "the-secret")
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
    conn: MuleSoftConnector,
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
        assert isinstance(MuleSoftConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await MuleSoftConnector().spec()
        assert pkg.name == "mulesoft"
        assert {c.name for c in pkg.capabilities} == {
            "list_applications", "list_apis", "get_application", "trigger_flow"
        }

    async def test_spec_list_apps_paginates(self) -> None:
        pkg = await MuleSoftConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_applications"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_client_secret(self) -> None:
        with pytest.raises(ConfigError, match="client_secret"):
            await MuleSoftConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_client_id(self) -> None:
        with pytest.raises(ConfigError, match="client_id"):
            await MuleSoftConnector().validate(make_config(client_id=""))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await MuleSoftConnector().validate(make_config(page_size=9999))

    async def test_validate_accepts_good_config(self) -> None:
        await MuleSoftConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await MuleSoftConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Application", "Api", "Flow"}

    async def test_plan_get_app_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="application_id"):
            await MuleSoftConnector().plan(make_config(), "get_application", {})

    async def test_plan_trigger_requires_leading_slash_path(self) -> None:
        with pytest.raises(ConfigError, match="flow_path"):
            await MuleSoftConnector().plan(
                make_config(), "trigger_flow", {"flow_path": "no-slash"}
            )

    async def test_plan_trigger_rejects_non_object_payload(self) -> None:
        with pytest.raises(ConfigError, match="payload"):
            await MuleSoftConnector().plan(
                make_config(), "trigger_flow", {"flow_path": "/x", "payload": "nope"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await MuleSoftConnector().plan(make_config(), "delete_app", {})

    async def test_health(self) -> None:
        assert (await MuleSoftConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await MuleSoftConnector().health(make_config(client_id=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_exchange_then_bearer(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "app1"}]})])
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.post_calls[0]
        assert token_call["data"]["grant_type"] == "client_credentials"
        assert token_call["data"]["client_secret"] == "the-secret"
        assert http.get_calls[0][2]["Authorization"] == "Bearer anypoint-token"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": []})])
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_applications_bare_array_offset_paginates(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, [{"id": f"app{i}"} for i in range(100)]),
                (200, [{"id": "app100"}]),
            ]
        )
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 101
        assert http.get_calls[1][1]["offset"] == 100

    async def test_list_apis_data_envelope_single_short_page(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"apis": [{"id": "api1"}]})])
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_apis", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["api1"]

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, [{"id": f"app{i}"} for i in range(100)])]
        )
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {"max_events": 5})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 5

    async def test_get_application_returns_body(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "app9", "status": "RUNNING"})])
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_application", {"application_id": "app9"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["status"] == "RUNNING"

    async def test_get_application_empty_is_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_application", {"application_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# trigger_flow (action)
# ---------------------------------------------------------------------------


class TestTrigger:
    async def test_trigger_posts_payload(self) -> None:
        http = FakeHTTPClient(post_response=(202, {"accepted": True}))
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "trigger_flow", {"flow_path": "/api/reprocess", "payload": {"x": 1}}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        msg_call = http.post_calls[1]
        assert msg_call["url"].endswith("/api/reprocess")
        assert msg_call["json"] == {"x": 1}

    async def test_trigger_server_error_is_transient(self) -> None:
        http = FakeHTTPClient(post_response=(503, {}))
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "trigger_flow", {"flow_path": "/x", "payload": {}})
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
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "app1", POISON_MARKER: True}]})]
        )
        conn = MuleSoftConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_applications", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

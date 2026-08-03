"""Unit tests for MonitoringApmConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a live
APM. The 9-method contract is exercised by ``TestContract``; api-key + app-key
auth, the flexible-envelope pagination, query_metrics, acknowledge_alert, the
error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_monitoring_apm import (
    POISON_MARKER,
    HTTPResponse,
    MonitoringApmConnector,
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

_BASE = "https://api.monitoring.example/api/v1"
_API_REF = "vault://kv/data/tenants/acme/apm#api_key"
_APP_REF = "vault://kv/data/tenants/acme/apm#app_key"


class FakeHTTPClient:
    def __init__(
        self,
        *,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, dict[str, Any]] | None = None,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"acknowledged": True})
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


def _refs(*, with_app: bool = False) -> dict[str, SecretRef]:
    refs = {"api_key": SecretRef(uri=_API_REF)}
    if with_app:
        refs["app_key"] = SecretRef(uri=_APP_REF)
    return refs


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": _BASE}
    for key in (
        "base_url", "alerts_path", "monitors_path", "metrics_path",
        "api_key_header", "api_key_prefix", "app_key_header", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="monitoring-apm",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(*, with_resolver: bool = True, with_app: bool = False) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_API_REF, "apikey-123")
        if with_app:
            resolver.register(_APP_REF, "appkey-456")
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
    conn: MonitoringApmConnector,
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
        assert isinstance(MonitoringApmConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await MonitoringApmConnector().spec()
        assert pkg.name == "monitoring-apm"
        names = {c.name for c in pkg.capabilities}
        assert names == {
            "list_alerts", "list_monitors", "query_metrics", "acknowledge_alert"
        }

    async def test_spec_list_alerts_paginates(self) -> None:
        pkg = await MonitoringApmConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "list_alerts")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_api_key(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await MonitoringApmConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_https_base(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await MonitoringApmConnector().validate(make_config(base_url="http://x"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await MonitoringApmConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await MonitoringApmConnector().validate(make_config())

    async def test_discover_lists_objects(self) -> None:
        cat = await MonitoringApmConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Alert", "Monitor", "Metric"}

    async def test_plan_query_requires_query(self) -> None:
        with pytest.raises(ConfigError, match="query"):
            await MonitoringApmConnector().plan(make_config(), "query_metrics", {})

    async def test_plan_ack_requires_alert_id(self) -> None:
        with pytest.raises(ConfigError, match="alert_id"):
            await MonitoringApmConnector().plan(make_config(), "acknowledge_alert", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await MonitoringApmConnector().plan(make_config(), "delete_monitor", {})

    async def test_health(self) -> None:
        assert (await MonitoringApmConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await MonitoringApmConnector().health(make_config(page_size=0))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_api_key_header_default_bearer(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "a1"}]})])
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.get_calls[0][2]["Authorization"] == "Bearer apikey-123"

    async def test_custom_header_and_prefix(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "a1"}]})])
        conn = MonitoringApmConnector(http=http)
        cfg = make_config(api_key_header="DD-API-KEY", api_key_prefix="")
        plan = await conn.plan(cfg, "list_alerts", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.get_calls[0][2]["DD-API-KEY"] == "apikey-123"

    async def test_app_key_sent_when_present(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "a1"}]})])
        conn = MonitoringApmConnector(http=http)
        cfg = make_config(secret_refs=_refs(with_app=True))
        plan = await conn.plan(cfg, "list_alerts", {})
        await _drain(conn, make_context(with_app=True), cfg, plan)
        assert http.get_calls[0][2]["DD-APPLICATION-KEY"] == "appkey-456"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": []})])
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_alerts_paginates_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": "a1"}], "next_cursor": "c2"}),
                (200, {"data": [{"id": "a2"}]}),
            ]
        )
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["a1", "a2"]
        assert http.get_calls[1][1]["cursor"] == "c2"

    async def test_monitors_use_items_envelope_and_meta_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"items": [{"id": "m1"}], "meta": {"next": "n2"}}),
                (200, {"items": [{"id": "m2"}]}),
            ]
        )
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_monitors", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["m1", "m2"]

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": f"a{i}"} for i in range(10)]})]
        )
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_query_metrics_returns_body(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"series": [1, 2, 3]})])
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "query_metrics", {"query": "avg:cpu{*}", "from": "1", "to": "2"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["query"] == "avg:cpu{*}"
        assert rows[0]["result"] == {"series": [1, 2, 3]}
        assert http.get_calls[0][1]["query"] == "avg:cpu{*}"


# ---------------------------------------------------------------------------
# acknowledge_alert (action)
# ---------------------------------------------------------------------------


class TestAcknowledge:
    async def test_ack_posts_to_alert_path(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"acknowledged": True}))
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "acknowledge_alert", {"alert_id": "a99", "note": "on it"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        url, payload, _ = http.post_calls[0]
        assert url.endswith("/alerts/a99/acknowledge")
        assert payload == {"note": "on it"}

    async def test_ack_not_found_maps(self) -> None:
        http = FakeHTTPClient(post_response=(404, {}))
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "acknowledge_alert", {"alert_id": "bad"})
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
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "a1", POISON_MARKER: True}]})]
        )
        conn = MonitoringApmConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_alerts", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

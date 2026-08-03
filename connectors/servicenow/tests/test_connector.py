"""Unit tests for ServiceNowConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
the network. The 9-method contract is exercised by ``TestContract``; the
OAuth token exchange, offset pagination, incremental KB watermark/resume,
error taxonomy, and poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_servicenow import (
    POISON_MARKER,
    HTTPResponse,
    ServiceNowConnector,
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

_INSTANCE = "https://dev12345.service-now.com"
_CS = "vault://kv/data/tenants/acme/servicenow#client_secret"
_PW = "vault://kv/data/tenants/acme/servicenow#password"


# ---------------------------------------------------------------------------
# Test fake
# ---------------------------------------------------------------------------


class FakeHTTPClient:
    """Deterministic HTTP fake.

    ``token`` is the access token returned from the OAuth endpoint (unless
    ``token_status`` overrides with an error). ``get_pages`` is a list of
    row-lists returned in order from successive Table-API GETs;
    ``get_status`` (when set) forces an error status on every GET.
    ``write_record`` is the row echoed back from a Table-API create or
    update, and ``write_status`` forces an error on one. Every call is
    captured for assertions.

    ``post`` serves two unrelated endpoints — the OAuth token exchange
    (form-encoded ``data``) and a Table-API create (``json``) — so it
    branches on the URL rather than on which kwarg arrived.
    """

    def __init__(
        self,
        *,
        token: str = "tok-123",
        token_status: int = 200,
        get_pages: list[list[dict[str, Any]]] | None = None,
        get_record: dict[str, Any] | None = None,
        get_status: int | None = None,
        write_record: dict[str, Any] | None = None,
        write_status: int | None = None,
    ) -> None:
        self._token = token
        self._token_status = token_status
        self._pages = list(get_pages or [])
        self._record = get_record
        self._get_status = get_status
        self._write_record = write_record
        self._write_status = write_status
        self.get_calls: list[tuple[str, dict[str, Any]]] = []
        self.get_headers: list[dict[str, str]] = []
        self.post_calls: list[tuple[str, dict[str, Any]]] = []
        self.write_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.write_headers: list[dict[str, str]] = []
        self._page_idx = 0

    def _write_response(self) -> HTTPResponse:
        if self._write_status is not None:
            return HTTPResponse(self._write_status, {"error": {"message": "nope"}})
        return HTTPResponse(200, {"result": self._write_record or {}})

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        if url.endswith("/oauth_token.do") or json is None:
            self.post_calls.append((url, dict(data or {})))
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {"error": "invalid_client"})
            return HTTPResponse(
                200, {"access_token": self._token, "token_type": "Bearer"}
            )
        self.write_calls.append(("POST", url, dict(json)))
        self.write_headers.append(dict(headers or {}))
        return self._write_response()

    async def patch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.write_calls.append(("PATCH", url, dict(json or {})))
        self.write_headers.append(dict(headers or {}))
        return self._write_response()

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.get_calls.append((url, dict(params or {})))
        self.get_headers.append(dict(headers or {}))
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {"error": {"message": "boom"}})
        # Single-record fetch (…/table/{table}/{sys_id}) has no
        # sysparm_offset param.
        if params is None or "sysparm_offset" not in params:
            return HTTPResponse(200, {"result": self._record or {}})
        if self._page_idx >= len(self._pages):
            return HTTPResponse(200, {"result": []})
        rows = self._pages[self._page_idx]
        self._page_idx += 1
        return HTTPResponse(200, {"result": rows})


def _refs(*, with_password: bool = False) -> dict[str, SecretRef]:
    refs = {"client_secret": SecretRef(uri=_CS)}
    if with_password:
        refs["password"] = SecretRef(uri=_PW)
    return refs


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "instance_url": overrides.pop("instance_url", _INSTANCE),
        "client_id": overrides.pop("client_id", "cid-1"),
    }
    for key in (
        "grant_type",
        "username",
        "default_table",
        "page_size",
        "token_url",
        "event_tables",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="servicenow",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(
    *,
    with_resolver: bool = True,
    password: str | None = None,
    checkpoint: InMemoryCheckpointHandle | None = None,
) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_CS, "super-secret")
        if password is not None:
            resolver.register(_PW, password)
    return RunContext(
        run_id="run-1",
        tenant="acme",
        trace_id="trace-1",
        idempotency_key="idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=checkpoint or InMemoryCheckpointHandle(),
    )


async def _drain(
    conn: ServiceNowConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _row(sys_id: str, *, updated: str, **extra: Any) -> dict[str, Any]:
    rec = {"sys_id": sys_id, "number": f"INC{sys_id}", "sys_updated_on": updated}
    rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(ServiceNowConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await ServiceNowConnector().spec()
        assert pkg.name == "servicenow"
        assert pkg.version == "0.4.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {
            "list_incidents",
            "list_changes",
            "get_record",
            "sync_kb",
            "ingest_events",
            "create_incident",
            "update_incident",
            "create_change",
        }

    async def test_spec_sync_kb_advertises_pagination(self) -> None:
        pkg = await ServiceNowConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "sync_kb")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_secrets_are_optional_and_gated_by_mode(self) -> None:
        pkg = await ServiceNowConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["client_secret"].type == "secret"
        # Both secrets are schema-optional; validate() enforces them per
        # auth_mode (client_secret for oauth, password for basic).
        assert by_name["client_secret"].required is False
        assert by_name["password"].required is False
        assert by_name["auth_mode"].default == "oauth"

    async def test_validate_requires_https_instance(self) -> None:
        with pytest.raises(ConfigError, match="instance_url"):
            await ServiceNowConnector().validate(make_config(instance_url="http://x"))

    async def test_validate_requires_client_id(self) -> None:
        cfg = ConnectionConfig(
            connector="servicenow",
            connector_version="0.1.0",
            tenant="acme",
            values={"instance_url": _INSTANCE},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="client_id"):
            await ServiceNowConnector().validate(cfg)

    async def test_validate_rejects_bad_grant(self) -> None:
        with pytest.raises(ConfigError, match="grant_type"):
            await ServiceNowConnector().validate(make_config(grant_type="implicit"))

    async def test_validate_rejects_out_of_range_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await ServiceNowConnector().validate(make_config(page_size=99999))

    async def test_validate_requires_client_secret_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="servicenow",
            connector_version="0.1.0",
            tenant="acme",
            values={"instance_url": _INSTANCE, "client_id": "cid"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="client_secret"):
            await ServiceNowConnector().validate(cfg)

    async def test_validate_password_grant_requires_password_ref(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await ServiceNowConnector().validate(
                make_config(grant_type="password", username="me")
            )

    async def test_validate_accepts_good_config(self) -> None:
        await ServiceNowConnector().validate(make_config())

    async def test_every_capability_is_classified(self) -> None:
        """An unclassified capability is treated as read by the policy plane.

        Leaving one blank is what lets a write reach an MCP tool or a
        pipeline write sink without a gate, so the spec must name all of
        them rather than rely on the default.
        """
        pkg = await ServiceNowConnector().spec()
        unclassified = [c.name for c in pkg.capabilities if c.classification is None]
        assert unclassified == []

    async def test_read_capabilities_are_classified_read(self) -> None:
        pkg = await ServiceNowConnector().spec()
        by_name = {c.name: c for c in pkg.capabilities}
        for name in ("list_incidents", "list_changes", "get_record", "sync_kb"):
            assert by_name[name].classification is not None
            assert by_name[name].classification.value == "read"

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await ServiceNowConnector().discover(make_config())
        assert cat["instance"] == _INSTANCE
        tables = {o["table"] for o in cat["objects"]}
        assert tables == {
            "incident",
            "change_request",
            "kb_knowledge",
            "incident,em_alert",
        }

    async def test_discover_lists_the_write_capabilities(self) -> None:
        cat = await ServiceNowConnector().discover(make_config())
        by_table = {o["table"]: o for o in cat["objects"]}
        assert "create_incident" in by_table["incident"]["capabilities"]
        assert "update_incident" in by_table["incident"]["capabilities"]
        assert "create_change" in by_table["change_request"]["capabilities"]

    async def test_plan_sync_kb_uses_stable_plan_id(self) -> None:
        p1 = await ServiceNowConnector().plan(make_config(), "sync_kb", {})
        p2 = await ServiceNowConnector().plan(make_config(), "sync_kb", {})
        assert isinstance(p1, ExecutionPlan)
        assert p1.plan_id == p2.plan_id
        assert p1.hints["resumable"] is True

    async def test_plan_list_incidents_not_resumable(self) -> None:
        plan = await ServiceNowConnector().plan(make_config(), "list_incidents", {})
        assert plan.hints["resumable"] is False
        assert plan.hints["table"] == "incident"

    async def test_plan_get_record_requires_sys_id(self) -> None:
        with pytest.raises(ConfigError, match="sys_id"):
            await ServiceNowConnector().plan(make_config(), "get_record", {})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await ServiceNowConnector().plan(make_config(), "delete_record", {})

    async def test_health_reports_healthy_on_good_config(self) -> None:
        report = await ServiceNowConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_reports_unhealthy_on_bad_config(self) -> None:
        report = await ServiceNowConnector().health(
            make_config(instance_url="http://x")
        )
        assert report.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (OAuth token exchange)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_exchange_uses_client_credentials(self) -> None:
        http = FakeHTTPClient(get_pages=[[]])
        conn = ServiceNowConnector(http=http)
        plan = await conn.plan(make_config(), "list_incidents", {})
        await _drain(conn, make_context(), make_config(), plan)
        assert len(http.post_calls) == 1
        url, data = http.post_calls[0]
        assert url == f"{_INSTANCE}/oauth_token.do"
        assert data["grant_type"] == "client_credentials"
        assert data["client_id"] == "cid-1"
        assert data["client_secret"] == "super-secret"
        # The resolved bearer token rides on the Table-API GET auth header
        # implicitly — assert the GET happened after the token POST.
        assert http.get_calls

    async def test_password_grant_sends_username_and_password(self) -> None:
        http = FakeHTTPClient(get_pages=[[]])
        conn = ServiceNowConnector(http=http)
        cfg = make_config(
            grant_type="password",
            username="alice",
            secret_refs=_refs(with_password=True),
        )
        ctx = make_context(password="hunter2")
        plan = await conn.plan(cfg, "list_incidents", {})
        await _drain(conn, ctx, cfg, plan)
        _, data = http.post_calls[0]
        assert data["grant_type"] == "password"
        assert data["username"] == "alice"
        assert data["password"] == "hunter2"

    async def test_token_endpoint_failure_raises_auth_error(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = ServiceNowConnector(http=http)
        plan = await conn.plan(make_config(), "list_incidents", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), make_config(), plan)

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_pages=[[]])
        conn = ServiceNowConnector(http=http)
        plan = await conn.plan(make_config(), "list_incidents", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), make_config(), plan)


# ---------------------------------------------------------------------------
# Listing + pagination
# ---------------------------------------------------------------------------


class TestListing:
    async def test_list_incidents_paginates_until_short_page(self) -> None:
        http = FakeHTTPClient(
            get_pages=[
                [
                    _row("1", updated="2026-07-10 09:00:00"),
                    _row("2", updated="2026-07-10 09:01:00"),
                ],
                [_row("3", updated="2026-07-10 09:02:00")],
            ]
        )
        conn = ServiceNowConnector(http=http)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "list_incidents", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["sys_id"] for r in rows] == ["1", "2", "3"]
        # First GET offset 0, second offset 2, then stops (short page).
        offsets = [p["sysparm_offset"] for _, p in http.get_calls]
        assert offsets == [0, 2]

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_pages=[[_row(str(i), updated="2026-07-10 09:00:00") for i in range(5)]]
        )
        conn = ServiceNowConnector(http=http)
        cfg = make_config(page_size=5)
        plan = await conn.plan(cfg, "list_incidents", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_list_changes_hits_change_request_table(self) -> None:
        http = FakeHTTPClient(get_pages=[[_row("c1", updated="2026-07-10 09:00:00")]])
        conn = ServiceNowConnector(http=http)
        cfg = make_config(page_size=100)
        plan = await conn.plan(cfg, "list_changes", {})
        await _drain(conn, make_context(), cfg, plan)
        url, _ = http.get_calls[0]
        assert url.endswith("/api/now/table/change_request")

    async def test_get_record_returns_single_object(self) -> None:
        http = FakeHTTPClient(get_record=_row("abc", updated="2026-07-10 09:00:00"))
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_record", {"sys_id": "abc", "table": "incident"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["sys_id"] == "abc"

    async def test_get_record_missing_raises_not_found(self) -> None:
        http = FakeHTTPClient(get_record={})
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_record", {"sys_id": "nope"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# KB incremental sync + checkpoint
# ---------------------------------------------------------------------------


class TestSyncKb:
    async def test_sync_kb_checkpoints_watermark(self) -> None:
        cp = InMemoryCheckpointHandle()
        http = FakeHTTPClient(
            get_pages=[
                [
                    _row("k1", updated="2026-07-10 08:00:00"),
                    _row("k2", updated="2026-07-11 08:00:00"),
                ]
            ]
        )
        conn = ServiceNowConnector(http=http)
        cfg = make_config(page_size=2)
        ctx = make_context(checkpoint=cp)
        plan = await conn.plan(cfg, "sync_kb", {})
        rows = await _drain(conn, ctx, cfg, plan)
        assert len(rows) == 2
        latest = await cp.load(plan_id=plan.plan_id, partition_key="kb_knowledge/all")
        assert latest is not None
        assert "2026-07-11 08:00:00" in latest.token

    async def test_sync_kb_resume_filters_on_watermark(self) -> None:
        cp = InMemoryCheckpointHandle()
        # First run establishes a watermark.
        http1 = FakeHTTPClient(get_pages=[[_row("k1", updated="2026-07-10 08:00:00")]])
        conn1 = ServiceNowConnector(http=http1)
        cfg = make_config(page_size=1)
        ctx1 = make_context(checkpoint=cp)
        plan = await conn1.plan(cfg, "sync_kb", {})
        await _drain(conn1, ctx1, cfg, plan)

        # Second run: assert the encoded query carries the watermark filter.
        http2 = FakeHTTPClient(get_pages=[[]])
        conn2 = ServiceNowConnector(http=http2)
        ctx2 = make_context(checkpoint=cp)
        plan2 = await conn2.plan(cfg, "sync_kb", {})
        await _drain(conn2, ctx2, cfg, plan2)
        _, params = http2.get_calls[0]
        assert "sys_updated_on>2026-07-10 08:00:00" in params["sysparm_query"]
        assert "ORDERBYsys_updated_on" in params["sysparm_query"]


# ---------------------------------------------------------------------------
# Error taxonomy + poison
# ---------------------------------------------------------------------------


class TestErrorTaxonomy:
    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (429, RateLimitedError),
            (401, AuthError),
            (403, AuthError),
            (404, NotFoundError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_get_status_maps_to_taxonomy(self, status: int, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_incidents", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_pages=[[_row("p1", updated="2026-07-10 08:00:00", **{POISON_MARKER: True})]]
        )
        conn = ServiceNowConnector(http=http)
        cfg = make_config(page_size=1)
        plan = await conn.plan(cfg, "list_incidents", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Basic auth (developer-instance path)
# ---------------------------------------------------------------------------


def make_basic_config(**overrides: Any) -> ConnectionConfig:
    """Config for auth_mode=basic: username value + password secret ref."""
    values: dict[str, Any] = {
        "instance_url": overrides.pop("instance_url", _INSTANCE),
        "auth_mode": overrides.pop("auth_mode", "basic"),
        "username": overrides.pop("username", "svc-user"),
    }
    for key in ("default_table", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", {"password": SecretRef(uri=_PW)})
    return ConnectionConfig(
        connector="servicenow",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_basic_context(*, password: str = "s3cr3t!") -> RunContext:
    resolver = InMemorySecretResolver()
    resolver.register(_PW, password)
    return RunContext(
        run_id="run-b",
        tenant="acme",
        trace_id="trace-b",
        idempotency_key="idem-b",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=1,
        secrets=resolver,
        checkpoint=InMemoryCheckpointHandle(),
    )


class TestBasicAuth:
    async def test_validate_accepts_basic_config(self) -> None:
        await ServiceNowConnector().validate(make_basic_config())

    async def test_validate_basic_requires_username(self) -> None:
        cfg = ConnectionConfig(
            connector="servicenow",
            connector_version="0.1.0",
            tenant="acme",
            values={"instance_url": _INSTANCE, "auth_mode": "basic"},
            secret_refs={"password": SecretRef(uri=_PW)},
        )
        with pytest.raises(ConfigError, match="username"):
            await ServiceNowConnector().validate(cfg)

    async def test_validate_basic_requires_password_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="servicenow",
            connector_version="0.1.0",
            tenant="acme",
            values={"instance_url": _INSTANCE, "auth_mode": "basic", "username": "u"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="password"):
            await ServiceNowConnector().validate(cfg)

    async def test_validate_rejects_unknown_auth_mode(self) -> None:
        with pytest.raises(ConfigError, match="auth_mode"):
            await ServiceNowConnector().validate(
                make_basic_config(auth_mode="mtls")
            )

    async def test_basic_auth_sends_basic_header_and_no_token_post(self) -> None:
        http = FakeHTTPClient(get_pages=[[_row("1", updated="2026-07-10 09:00:00")]])
        conn = ServiceNowConnector(http=http)
        cfg = make_basic_config(username="svc-user", page_size=100)
        ctx = make_basic_context(password="p@ss")
        plan = await conn.plan(cfg, "list_incidents", {})
        rows = await _drain(conn, ctx, cfg, plan)
        assert [r["sys_id"] for r in rows] == ["1"]
        # No OAuth token exchange happened.
        assert http.post_calls == []
        # The GET carried an HTTP Basic header for svc-user:p@ss.
        import base64

        expected = "Basic " + base64.b64encode(b"svc-user:p@ss").decode("ascii")
        assert http.get_headers[0]["Authorization"] == expected

    async def test_basic_auth_without_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_pages=[[]])
        conn = ServiceNowConnector(http=http)
        cfg = make_basic_config()
        ctx = RunContext(
            run_id="run-b",
            tenant="acme",
            trace_id="trace-b",
            idempotency_key="idem-b",
            deadline=datetime.now(UTC) + timedelta(minutes=5),
            attempt=1,
            secrets=None,  # no resolver injected
            checkpoint=InMemoryCheckpointHandle(),
        )
        plan = await conn.plan(cfg, "list_incidents", {})
        with pytest.raises(AuthError):
            await _drain(conn, ctx, cfg, plan)


# ---------------------------------------------------------------------------
# Inbound event lane (landscape row L2)
# ---------------------------------------------------------------------------


def _incident_event(
    sys_id: str = "abc123",
    *,
    updated: str = "2026-07-26 08:15:00",
    operation: str = "insert",
    **extra: Any,
) -> dict[str, Any]:
    event = {
        "table": "incident",
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "operation": operation,
        "number": "INC0012345",
        "state": "1",
        "priority": "2",
        "short_description": "Payment gateway timing out",
    }
    event.update(extra)
    return event


def _alert_event(
    sys_id: str = "alert-1",
    *,
    updated: str = "2026-07-26 08:20:00",
    **extra: Any,
) -> dict[str, Any]:
    event = {
        "table": "em_alert",
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "operation": "insert",
        "number": "ALERT0001",
        "state": "Open",
        "severity": "1",
        "description": "Node unreachable",
    }
    event.update(extra)
    return event


class TestIngestEvents:
    """The one lane ServiceNow drives rather than the platform."""

    async def test_spec_declares_webhook_mode_and_event_classification(self) -> None:
        pkg = await ServiceNowConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "ingest_events"
        )
        assert cap.mode is CapabilityMode.WEBHOOK
        assert cap.classification is not None
        assert cap.classification.value == "event"

    async def test_normalises_an_incident_event(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(cfg, "ingest_events", {"events": [_incident_event()]})
        rows = await _drain(conn, make_context(), cfg, plan)

        assert len(rows) == 1
        rec = rows[0]
        assert rec["event_kind"] == "incident"
        assert rec["event_id"] == "incident:abc123:2026-07-26 08:15:00"
        assert rec["occurred_at"] == "2026-07-26T08:15:00+00:00"
        assert rec["operation"] == "insert"
        assert rec["number"] == "INC0012345"
        # Incidents have no `severity`; priority fills the common field.
        assert rec["severity"] == "2"
        assert rec["short_description"] == "Payment gateway timing out"
        assert rec["raw"]["priority"] == "2"

    async def test_normalises_an_alert_event(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(cfg, "ingest_events", {"events": [_alert_event()]})
        rows = await _drain(conn, make_context(), cfg, plan)

        rec = rows[0]
        assert rec["event_kind"] == "alert"
        assert rec["severity"] == "1"
        # Alerts carry `description`, not `short_description`.
        assert rec["short_description"] == "Node unreachable"

    async def test_incidents_and_alerts_share_one_shape(self) -> None:
        """Both sources must be consumable without branching on kind."""
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(
            cfg, "ingest_events", {"events": [_incident_event(), _alert_event()]}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 2
        assert rows[0].keys() == rows[1].keys()
        assert [r["event_kind"] for r in rows] == ["incident", "alert"]

    async def test_accepts_a_single_body_as_well_as_a_batch(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(cfg, "ingest_events", {"body": _incident_event()})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1

    async def test_event_id_is_stable_for_a_retry_of_the_same_version(self) -> None:
        """The dedup key must not change when the sender re-drives."""
        conn = ServiceNowConnector()
        cfg = make_config()
        first = await conn.plan(cfg, "ingest_events", {"events": [_incident_event()]})
        again = await conn.plan(cfg, "ingest_events", {"events": [_incident_event()]})
        assert first.plan_id == again.plan_id

        rows_a = await _drain(conn, make_context(), cfg, first)
        rows_b = await _drain(conn, make_context(), cfg, again)
        assert rows_a[0]["event_id"] == rows_b[0]["event_id"]

    async def test_event_id_changes_when_the_record_changes(self) -> None:
        """A genuine update must not be mistaken for a duplicate."""
        conn = ServiceNowConnector()
        cfg = make_config()
        p1 = await conn.plan(
            cfg,
            "ingest_events",
            {"events": [_incident_event(updated="2026-07-26 08:15:00")]},
        )
        p2 = await conn.plan(
            cfg,
            "ingest_events",
            {"events": [_incident_event(updated="2026-07-26 09:00:00")]},
        )
        assert p1.plan_id != p2.plan_id

    async def test_needs_no_outbound_credentials(self) -> None:
        """Intake must not fail because the OAuth secret is unreachable.

        The payload already arrived; resolving a token here would couple
        event delivery to an unrelated dependency.
        """
        http = FakeHTTPClient()
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        ctx = RunContext(
            run_id="run-e",
            tenant="acme",
            trace_id="trace-e",
            idempotency_key="idem-e",
            deadline=datetime.now(UTC) + timedelta(minutes=5),
            attempt=1,
            secrets=None,  # no resolver at all
            checkpoint=InMemoryCheckpointHandle(),
        )
        plan = await conn.plan(cfg, "ingest_events", {"events": [_incident_event()]})
        rows = await _drain(conn, ctx, cfg, plan)
        assert len(rows) == 1
        assert http.post_calls == []
        assert http.get_calls == []

    async def test_drops_events_from_tables_outside_the_allowlist(self) -> None:
        """One stray table must not dead-letter the whole batch."""
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "ingest_events",
            {
                "events": [
                    _incident_event(),
                    {"table": "sys_user", "sys_id": "u1", "sys_updated_on": "x"},
                ]
            },
        )
        assert plan.hints["count"] == 1
        assert plan.hints["dropped"] == 1
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["table"] for r in rows] == ["incident"]

    async def test_event_tables_can_narrow_what_is_accepted(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config(event_tables=["incident"])
        with pytest.raises(ConfigError, match="accepted tables"):
            await conn.plan(cfg, "ingest_events", {"events": [_alert_event()]})

    async def test_validate_rejects_an_unmappable_event_table(self) -> None:
        with pytest.raises(ConfigError, match="event_tables"):
            await ServiceNowConnector().validate(
                make_config(event_tables=["sys_user"])
            )

    async def test_empty_delivery_is_rejected(self) -> None:
        conn = ServiceNowConnector()
        with pytest.raises(ConfigError, match="non-empty"):
            await conn.plan(make_config(), "ingest_events", {"events": []})

    async def test_unparseable_timestamp_is_passed_through(self) -> None:
        """A format we don't recognise must not be silently invented."""
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(
            cfg, "ingest_events", {"events": [_incident_event(updated="26/07/2026")]}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["occurred_at"] == "26/07/2026"

    async def test_poison_event_trips_terminal_error(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "ingest_events",
            {"events": [_incident_event(**{POISON_MARKER: True})]},
        )
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Write lane (Table-API POST / PATCH)
# ---------------------------------------------------------------------------


_CREATED = {
    "sys_id": "new-1",
    "number": "INC0099999",
    "sys_updated_on": "2026-07-31 10:00:00",
}


class TestWriteLaneSpec:
    """What the manifest promises the policy plane about these writes."""

    @pytest.mark.parametrize(
        "name", ["create_incident", "update_incident", "create_change"]
    )
    async def test_write_capability_is_classified_and_gated(self, name: str) -> None:
        pkg = await ServiceNowConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == name)
        assert cap.mode is CapabilityMode.REQUEST_RESPONSE
        assert cap.classification is not None
        assert cap.classification.value == "write"
        # HUMAN/JIT are the only gates a built enforcement point reads; a
        # POLICY gate here would silently mean "ungated".
        assert cap.gate.value == "human"

    @pytest.mark.parametrize(
        "name", ["create_incident", "update_incident", "create_change"]
    )
    async def test_write_capability_declares_a_blast_radius(self, name: str) -> None:
        pkg = await ServiceNowConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == name)
        assert cap.blast_radius.value != "none"


class TestCreate:
    async def test_create_incident_posts_json_to_the_incident_table(self) -> None:
        http = FakeHTTPClient(write_record=_CREATED)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "create_incident",
            {"short_description": "Payments down", "urgency": "1"},
        )
        rows = await _drain(conn, make_context(), cfg, plan)

        assert rows == [_CREATED]
        method, url, body = http.write_calls[0]
        assert method == "POST"
        assert url == f"{_INSTANCE}/api/now/table/incident"
        assert body == {"short_description": "Payments down", "urgency": "1"}

    async def test_create_change_posts_to_the_change_request_table(self) -> None:
        http = FakeHTTPClient(write_record={"sys_id": "chg-1"})
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "create_change", {"short_description": "Rotate certs"}
        )
        await _drain(conn, make_context(), cfg, plan)
        _, url, _ = http.write_calls[0]
        assert url == f"{_INSTANCE}/api/now/table/change_request"

    async def test_write_sends_a_json_content_type_and_bearer_token(self) -> None:
        http = FakeHTTPClient(write_record=_CREATED)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "create_incident", {"short_description": "x"})
        await _drain(conn, make_context(), cfg, plan)
        sent = http.write_headers[0]
        assert sent["Content-Type"] == "application/json"
        assert sent["Authorization"] == "Bearer tok-123"

    @pytest.mark.parametrize("capability", ["create_incident", "create_change"])
    async def test_create_refuses_a_blank_summary_before_calling(
        self, capability: str
    ) -> None:
        """A blank create would file a row somebody has to triage."""
        http = FakeHTTPClient(write_record=_CREATED)
        conn = ServiceNowConnector(http=http)
        with pytest.raises(ConfigError, match="short_description"):
            await conn.plan(make_config(), capability, {"urgency": "1"})
        assert http.write_calls == []

    async def test_create_plan_id_is_stable_for_the_same_payload(self) -> None:
        """The approval reconciler re-renders a payload and re-plans it."""
        conn = ServiceNowConnector()
        cfg = make_config()
        fields = {"short_description": "Payments down", "urgency": "1"}
        first = await conn.plan(cfg, "create_incident", dict(fields))
        again = await conn.plan(cfg, "create_incident", dict(reversed(list(fields.items()))))
        assert first.plan_id == again.plan_id

    async def test_create_plan_id_changes_with_the_payload(self) -> None:
        conn = ServiceNowConnector()
        cfg = make_config()
        a = await conn.plan(cfg, "create_incident", {"short_description": "one"})
        b = await conn.plan(cfg, "create_incident", {"short_description": "two"})
        assert a.plan_id != b.plan_id


class TestUpdate:
    async def test_update_incident_patches_by_sys_id(self) -> None:
        http = FakeHTTPClient(write_record={"sys_id": "abc", "state": "6"})
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "update_incident", {"sys_id": "abc", "state": "6"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)

        assert rows[0]["state"] == "6"
        method, url, body = http.write_calls[0]
        assert method == "PATCH"
        assert url == f"{_INSTANCE}/api/now/table/incident/abc"
        # sys_id addresses the row; sending it as a column would ask
        # ServiceNow to rewrite the primary key.
        assert body == {"state": "6"}

    async def test_update_requires_a_sys_id(self) -> None:
        conn = ServiceNowConnector()
        with pytest.raises(ConfigError, match="sys_id"):
            await conn.plan(make_config(), "update_incident", {"state": "6"})

    async def test_update_refuses_a_patch_with_nothing_to_change(self) -> None:
        """A no-op PATCH would spend an approval on nothing."""
        conn = ServiceNowConnector()
        with pytest.raises(ConfigError, match="at least one field"):
            await conn.plan(make_config(), "update_incident", {"sys_id": "abc"})

    async def test_update_of_a_missing_record_is_not_found(self) -> None:
        http = FakeHTTPClient(write_status=404)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "update_incident", {"sys_id": "gone", "state": "6"}
        )
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


class TestWriteInputGuards:
    async def test_a_nested_value_is_refused(self) -> None:
        """A pipeline `map` binding a whole object must not be stringified."""
        conn = ServiceNowConnector()
        with pytest.raises(ConfigError, match="must be a scalar"):
            await conn.plan(
                make_config(),
                "create_incident",
                {"short_description": "x", "caller_id": {"email": "a@b.c"}},
            )

    async def test_a_none_value_is_dropped_rather_than_sent_as_null(self) -> None:
        """Null would clear a column the caller never meant to name."""
        http = FakeHTTPClient(write_record=_CREATED)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "create_incident",
            {"short_description": "x", "assignment_group": None},
        )
        await _drain(conn, make_context(), cfg, plan)
        _, _, body = http.write_calls[0]
        assert body == {"short_description": "x"}

    async def test_poison_input_refuses_before_any_call(self) -> None:
        http = FakeHTTPClient(write_record=_CREATED)
        conn = ServiceNowConnector(http=http)
        with pytest.raises(TerminalError):
            await conn.plan(
                make_config(),
                "create_incident",
                {"short_description": "x", POISON_MARKER: True},
            )
        assert http.write_calls == []


class TestWriteErrors:
    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (429, RateLimitedError),
            (401, AuthError),
            (403, AuthError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_write_status_maps_to_taxonomy(
        self, status: int, exc: type[Exception]
    ) -> None:
        http = FakeHTTPClient(write_status=status)
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "create_incident", {"short_description": "x"})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_a_write_that_echoes_nothing_is_terminal(self) -> None:
        """A 200 with no record leaves the caller no sys_id to reconcile."""
        http = FakeHTTPClient(write_record={})
        conn = ServiceNowConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "create_incident", {"short_description": "x"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

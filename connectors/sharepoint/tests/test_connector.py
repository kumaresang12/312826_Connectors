"""Unit tests for SharePointConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
Microsoft Graph. The 9-method contract is exercised by ``TestContract``;
the Entra token exchange, delta pagination + deltaLink checkpoint/resume,
site listing, error taxonomy, and poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_sharepoint import (
    POISON_MARKER,
    HTTPResponse,
    SharePointConnector,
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

_TENANT = "contoso.onmicrosoft.com"
_DRIVE = "b!driveid"
_CS = "vault://kv/data/tenants/acme/sharepoint#client_secret"


# ---------------------------------------------------------------------------
# Test fake
# ---------------------------------------------------------------------------


class FakeHTTPClient:
    """Deterministic Graph fake.

    ``token`` is the app-only token returned from the Entra endpoint
    (unless ``token_status`` forces an error). ``get_responses`` is a list
    of ``(status, body)`` returned in order from successive GETs;
    ``get_status`` (when set) forces an error status on every GET. Every
    call is captured for assertions.
    """

    def __init__(
        self,
        *,
        token: str = "graph-tok",
        token_status: int = 200,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
    ) -> None:
        self._token = token
        self._token_status = token_status
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self.get_calls: list[tuple[str, dict[str, Any]]] = []
        self.post_calls: list[tuple[str, dict[str, Any]]] = []
        self._idx = 0

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.post_calls.append((url, dict(data or {})))
        if self._token_status != 200:
            return HTTPResponse(self._token_status, {"error": "invalid_client"})
        return HTTPResponse(200, {"access_token": self._token, "token_type": "Bearer"})

    async def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.get_calls.append((url, dict(params or {})))
        if self._get_status is not None:
            return HTTPResponse(self._get_status, {"error": {"message": "boom"}})
        if self._idx >= len(self._responses):
            return HTTPResponse(200, {"value": []})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"client_secret": SecretRef(uri=_CS)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "tenant_id": overrides.pop("tenant_id", _TENANT),
        "client_id": overrides.pop("client_id", "app-1"),
    }
    for key in ("site_id", "drive_id", "graph_base_url", "login_base_url", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    values.setdefault("drive_id", _DRIVE)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="sharepoint",
        connector_version="0.1.0",
        tenant="acme",
        values=values,
        secret_refs=secret_refs,
        **overrides,
    )


def make_context(
    *,
    with_resolver: bool = True,
    checkpoint: InMemoryCheckpointHandle | None = None,
) -> RunContext:
    resolver = None
    if with_resolver:
        resolver = InMemorySecretResolver()
        resolver.register(_CS, "app-secret")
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
    conn: SharePointConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _item(item_id: str, **extra: Any) -> dict[str, Any]:
    rec = {"id": item_id, "name": f"file-{item_id}.md"}
    rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(SharePointConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await SharePointConnector().spec()
        assert pkg.name == "sharepoint"
        assert pkg.version == "0.1.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"sync_documents", "list_sites", "get_item"}

    async def test_spec_sync_documents_advertises_pagination(self) -> None:
        pkg = await SharePointConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "sync_documents")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_client_secret_is_required_secret(self) -> None:
        pkg = await SharePointConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["client_secret"].type == "secret"
        assert by_name["client_secret"].required is True

    async def test_validate_requires_tenant_id(self) -> None:
        cfg = ConnectionConfig(
            connector="sharepoint",
            connector_version="0.1.0",
            tenant="acme",
            values={"client_id": "app"},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="tenant_id"):
            await SharePointConnector().validate(cfg)

    async def test_validate_requires_client_id(self) -> None:
        cfg = ConnectionConfig(
            connector="sharepoint",
            connector_version="0.1.0",
            tenant="acme",
            values={"tenant_id": _TENANT},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="client_id"):
            await SharePointConnector().validate(cfg)

    async def test_validate_rejects_out_of_range_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await SharePointConnector().validate(make_config(page_size=5000))

    async def test_validate_requires_client_secret_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="sharepoint",
            connector_version="0.1.0",
            tenant="acme",
            values={"tenant_id": _TENANT, "client_id": "app"},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="client_secret"):
            await SharePointConnector().validate(cfg)

    async def test_validate_accepts_good_config(self) -> None:
        await SharePointConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await SharePointConnector().discover(make_config())
        assert cat["drive_id"] == _DRIVE
        names = {o["name"] for o in cat["objects"]}
        assert names == {"Site", "DriveItem"}

    async def test_plan_sync_documents_uses_stable_plan_id(self) -> None:
        p1 = await SharePointConnector().plan(make_config(), "sync_documents", {})
        p2 = await SharePointConnector().plan(make_config(), "sync_documents", {})
        assert isinstance(p1, ExecutionPlan)
        assert p1.plan_id == p2.plan_id
        assert p1.hints["resumable"] is True

    async def test_plan_list_sites_not_resumable(self) -> None:
        plan = await SharePointConnector().plan(make_config(), "list_sites", {})
        assert plan.hints["resumable"] is False

    async def test_plan_get_item_requires_item_id(self) -> None:
        with pytest.raises(ConfigError, match="item_id"):
            await SharePointConnector().plan(make_config(), "get_item", {})

    async def test_plan_drive_scoped_requires_drive_or_site(self) -> None:
        cfg = ConnectionConfig(
            connector="sharepoint",
            connector_version="0.1.0",
            tenant="acme",
            values={"tenant_id": _TENANT, "client_id": "app"},
            secret_refs=_refs(),
        )
        with pytest.raises(ConfigError, match="drive_id or site_id"):
            await SharePointConnector().plan(cfg, "sync_documents", {})

    async def test_plan_falls_back_to_site_drive(self) -> None:
        cfg = ConnectionConfig(
            connector="sharepoint",
            connector_version="0.1.0",
            tenant="acme",
            values={"tenant_id": _TENANT, "client_id": "app", "site_id": "site-9"},
            secret_refs=_refs(),
        )
        plan = await SharePointConnector().plan(cfg, "sync_documents", {})
        assert plan.hints["drive_path"] == "sites/site-9/drive"

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await SharePointConnector().plan(make_config(), "delete_item", {})

    async def test_health_reports_healthy_on_good_config(self) -> None:
        report = await SharePointConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_reports_unhealthy_on_bad_config(self) -> None:
        report = await SharePointConnector().health(make_config(page_size=5000))
        assert report.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (Entra token exchange)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_exchange_uses_client_credentials_scope(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": [], "@odata.deltaLink": "d1"})])
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_documents", {})
        await _drain(conn, make_context(), cfg, plan)
        assert len(http.post_calls) == 1
        url, data = http.post_calls[0]
        assert url == f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
        assert data["grant_type"] == "client_credentials"
        assert data["scope"] == "https://graph.microsoft.com/.default"
        assert data["client_secret"] == "app-secret"

    async def test_token_endpoint_failure_raises_auth_error(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_documents", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"value": []})])
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_documents", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Delta sync + checkpoint
# ---------------------------------------------------------------------------


class TestSyncDocuments:
    async def test_delta_paginates_nextlink_then_stores_deltalink(self) -> None:
        cp = InMemoryCheckpointHandle()
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [_item("1"), _item("2")], "@odata.nextLink": "https://g/next"}),
                (200, {"value": [_item("3")], "@odata.deltaLink": "https://g/delta-final"}),
            ]
        )
        conn = SharePointConnector(http=http)
        cfg = make_config(page_size=2)
        ctx = make_context(checkpoint=cp)
        plan = await conn.plan(cfg, "sync_documents", {})
        rows = await _drain(conn, ctx, cfg, plan)
        assert [r["id"] for r in rows] == ["1", "2", "3"]
        # Second GET followed the absolute nextLink verbatim.
        assert http.get_calls[1][0] == "https://g/next"
        latest = await cp.load(plan_id=plan.plan_id, partition_key=f"drives/{_DRIVE}")
        assert latest is not None
        assert "https://g/delta-final" in latest.token

    async def test_delta_resume_uses_stored_deltalink(self) -> None:
        cp = InMemoryCheckpointHandle()
        # First run stores a deltaLink.
        http1 = FakeHTTPClient(
            get_responses=[(200, {"value": [_item("1")], "@odata.deltaLink": "https://g/delta-1"})]
        )
        conn1 = SharePointConnector(http=http1)
        cfg = make_config(page_size=50)
        ctx1 = make_context(checkpoint=cp)
        plan = await conn1.plan(cfg, "sync_documents", {})
        await _drain(conn1, ctx1, cfg, plan)

        # Second run must resume by GETting the stored deltaLink first.
        http2 = FakeHTTPClient(
            get_responses=[(200, {"value": [_item("2")], "@odata.deltaLink": "https://g/delta-2"})]
        )
        conn2 = SharePointConnector(http=http2)
        ctx2 = make_context(checkpoint=cp)
        plan2 = await conn2.plan(cfg, "sync_documents", {})
        rows = await _drain(conn2, ctx2, cfg, plan2)
        assert [r["id"] for r in rows] == ["2"]
        assert http2.get_calls[0][0] == "https://g/delta-1"

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [_item(str(i)) for i in range(10)], "@odata.deltaLink": "d"})
            ]
        )
        conn = SharePointConnector(http=http)
        cfg = make_config(page_size=10)
        plan = await conn.plan(cfg, "sync_documents", {"max_events": 4})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 4


# ---------------------------------------------------------------------------
# List sites + get item
# ---------------------------------------------------------------------------


class TestReadTools:
    async def test_list_sites_follows_nextlink(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"value": [{"id": "s1"}], "@odata.nextLink": "https://g/sites2"}),
                (200, {"value": [{"id": "s2"}]}),
            ]
        )
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_sites", {"search": "eng"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["s1", "s2"]
        assert http.get_calls[0][1]["search"] == "eng"

    async def test_get_item_returns_single_object(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _item("xyz"))])
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_item", {"item_id": "xyz"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["id"] == "xyz"

    async def test_get_item_missing_raises_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_item", {"item_id": "nope"})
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
            (403, AuthError),
            (404, NotFoundError),
            (503, TransientTargetError),
            (400, TerminalError),
        ],
    )
    async def test_get_status_maps_to_taxonomy(self, status: int, exc: type[Exception]) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = SharePointConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_documents", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "value": [_item("p1", **{POISON_MARKER: True})],
                        "@odata.deltaLink": "d",
                    },
                )
            ]
        )
        conn = SharePointConnector(http=http)
        cfg = make_config(page_size=1)
        plan = await conn.plan(cfg, "sync_documents", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

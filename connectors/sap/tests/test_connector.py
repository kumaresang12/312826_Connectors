"""Unit tests for SapConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a SAP
Gateway. ``TestContract`` exercises the 9-method contract; HTTP Basic auth,
OData v2/v4 pagination, get_entity, the CSRF-guarded create_entity action lane,
the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_sap import POISON_MARKER, HTTPResponse, SapConnector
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

_SECRET_REF = "vault://kv/data/tenants/acme/sap#password"


class FakeHTTPClient:
    """Deterministic fake driving GET pages and a POST for create."""

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any, dict[str, str]]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (201, {"d": {"ID": "new-1"}})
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
            return HTTPResponse(200, {"d": {"results": []}})
        status, body, hdrs = self._get_responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body, hdrs)

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.posts.append(
            {"url": url, "json": json, "headers": dict(headers or {})}
        )
        status, body = self._post_response
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"password": SecretRef(uri=_SECRET_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "base_url": "https://sap.example.com",
        "service_path": "/sap/opu/odata/sap/API_BUSINESS_PARTNER",
        "username": "CF_TECH",
    }
    for key in ("base_url", "service_path", "username", "sap_client", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="sap",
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
        resolver.register(_SECRET_REF, "s3cr3t")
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
    conn: SapConnector,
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
        assert isinstance(SapConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await SapConnector().spec()
        assert pkg.name == "sap"
        assert {c.name for c in pkg.capabilities} == {
            "query_entities", "get_entity", "create_entity"
        }

    async def test_spec_query_paginates(self) -> None:
        pkg = await SapConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "query_entities"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_secret(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await SapConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_https(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await SapConnector().validate(make_config(base_url="http://sap"))

    async def test_validate_requires_service_path(self) -> None:
        with pytest.raises(ConfigError, match="service_path"):
            await SapConnector().validate(make_config(service_path="relative"))

    async def test_validate_rejects_bad_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await SapConnector().validate(make_config(page_size=0))

    async def test_validate_accepts_good_config(self) -> None:
        await SapConnector().validate(make_config(sap_client="100", page_size=50))

    async def test_discover_objects(self) -> None:
        cat = await SapConnector().discover(make_config())
        assert cat["objects"][0]["capabilities"] == [
            "query_entities", "get_entity", "create_entity"
        ]

    async def test_plan_requires_entity_set(self) -> None:
        with pytest.raises(ConfigError, match="entity_set"):
            await SapConnector().plan(make_config(), "query_entities", {})

    async def test_plan_get_requires_key(self) -> None:
        with pytest.raises(ConfigError, match="key"):
            await SapConnector().plan(
                make_config(), "get_entity", {"entity_set": "A_BusinessPartner"}
            )

    async def test_plan_create_requires_body(self) -> None:
        with pytest.raises(ConfigError, match="body"):
            await SapConnector().plan(
                make_config(), "create_entity", {"entity_set": "A_BusinessPartner"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await SapConnector().plan(make_config(), "drop_table", {})

    async def test_health(self) -> None:
        assert (await SapConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await SapConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (HTTP Basic)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_basic_auth_header(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"d": {"results": [{"ID": "bp1"}]}}, {})]
        )
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "query_entities", {"entity_set": "A_BusinessPartner"}
        )
        await _drain(conn, make_context(), cfg, plan)
        expected = base64.b64encode(b"CF_TECH:s3cr3t").decode()
        assert http.gets[0]["headers"]["Authorization"] == f"Basic {expected}"

    async def test_sap_client_param(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"d": {"results": [{"ID": "bp1"}]}}, {})]
        )
        conn = SapConnector(http=http)
        cfg = make_config(sap_client="100")
        plan = await conn.plan(
            cfg, "query_entities", {"entity_set": "A_BusinessPartner"}
        )
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["params"]["sap-client"] == "100"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "query_entities", {"entity_set": "A_BusinessPartner"}
        )
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads (OData v2 + v4 pagination)
# ---------------------------------------------------------------------------


class TestReads:
    async def test_query_v2_follows_next(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {"d": {"results": [{"ID": "bp1"}], "__next": "https://sap/next"}},
                    {},
                ),
                (200, {"d": {"results": [{"ID": "bp2"}]}}, {}),
            ]
        )
        conn = SapConnector(http=http)
        cfg = make_config(page_size=1)
        plan = await conn.plan(
            cfg, "query_entities", {"entity_set": "A_BusinessPartner"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["ID"] for r in rows] == ["bp1", "bp2"]
        assert http.gets[1]["url"] == "https://sap/next"

    async def test_query_v4_follows_odata_next(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {"value": [{"ID": "bp1"}], "@odata.nextLink": "https://sap/v4next"},
                    {},
                ),
                (200, {"value": [{"ID": "bp2"}]}, {}),
            ]
        )
        conn = SapConnector(http=http)
        cfg = make_config(page_size=1)
        plan = await conn.plan(cfg, "query_entities", {"entity_set": "Products"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["ID"] for r in rows] == ["bp1", "bp2"]

    async def test_query_skip_pagination_when_no_next(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"d": {"results": [{"ID": "a"}, {"ID": "b"}]}}, {}),
                (200, {"d": {"results": [{"ID": "c"}]}}, {}),
            ]
        )
        conn = SapConnector(http=http)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "query_entities", {"entity_set": "X"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["ID"] for r in rows] == ["a", "b", "c"]
        assert http.gets[1]["params"]["$skip"] == 2

    async def test_query_passes_select_and_filter(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"d": {"results": []}}, {})])
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "query_entities",
            {"entity_set": "X", "select": "ID,Name", "filter": "Country eq 'US'"},
        )
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["params"]["$select"] == "ID,Name"
        assert http.gets[0]["params"]["$filter"] == "Country eq 'US'"

    async def test_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"d": {"results": [{"ID": f"bp{i}"} for i in range(100)]}}, {})
            ]
        )
        conn = SapConnector(http=http)
        cfg = make_config(page_size=100)
        plan = await conn.plan(
            cfg, "query_entities", {"entity_set": "X", "max_events": 3}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_entity(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"d": {"ID": "bp1", "Name": "Acme"}}, {})]
        )
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "get_entity", {"entity_set": "A_BusinessPartner", "key": "bp1"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["Name"] == "Acme"
        assert http.gets[0]["url"].endswith("A_BusinessPartner('bp1')")

    async def test_get_entity_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"d": {}}, {})])
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "get_entity", {"entity_set": "X", "key": "missing"}
        )
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Action (create_entity + CSRF handshake)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_create_entity_does_csrf_then_post(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {}, {"x-csrf-token": "TOKEN-123"})],
            post_response=(201, {"d": {"ID": "new-bp"}}),
        )
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "create_entity",
            {"entity_set": "A_BusinessPartner", "body": {"Name": "New Co"}},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["entity"]["ID"] == "new-bp"
        # CSRF fetch happened on the GET, token replayed on the POST.
        assert http.gets[0]["headers"]["X-CSRF-Token"] == "Fetch"
        assert http.posts[0]["headers"]["X-CSRF-Token"] == "TOKEN-123"
        assert http.posts[0]["json"] == {"Name": "New Co"}

    async def test_create_entity_auth_failure_on_csrf(self) -> None:
        http = FakeHTTPClient(get_status=403)
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "create_entity", {"entity_set": "X", "body": {"a": 1}}
        )
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_create_entity_server_error_transient(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {}, {"x-csrf-token": "T"})],
            post_response=(503, {}),
        )
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "create_entity", {"entity_set": "X", "body": {"a": 1}}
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
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_entities", {"entity_set": "X"})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"d": {"results": [{"ID": "bp1", POISON_MARKER: True}]}}, {})
            ]
        )
        conn = SapConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_entities", {"entity_set": "X"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

"""Unit tests for ConfluenceConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches
Atlassian. The 9-method contract is exercised by ``TestContract``; Basic auth
header construction, cursor pagination + page normalization, space listing,
error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_confluence import (
    POISON_MARKER,
    ConfluenceConnector,
    HTTPResponse,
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

_BASE = "https://acme.atlassian.net"
_EMAIL = "svc@acme.io"
_TOKEN_REF = "vault://kv/data/tenants/acme/confluence#api_token"


# ---------------------------------------------------------------------------
# Test fake
# ---------------------------------------------------------------------------


class FakeHTTPClient:
    """Deterministic Confluence fake.

    ``get_responses`` is a list of ``(status, body)`` returned in order from
    successive GETs; ``get_status`` (when set) forces an error status on every
    GET. Every call is captured (url, params, headers) for assertions.
    """

    def __init__(
        self,
        *,
        get_responses: list[tuple[int, dict[str, Any]]] | None = None,
        get_status: int | None = None,
    ) -> None:
        self._responses = list(get_responses or [])
        self._get_status = get_status
        self.get_calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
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
            return HTTPResponse(self._get_status, {"errors": [{"title": "boom"}]})
        if self._idx >= len(self._responses):
            return HTTPResponse(200, {"results": []})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"api_token": SecretRef(uri=_TOKEN_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {
        "base_url": overrides.pop("base_url", _BASE),
        "email": overrides.pop("email", _EMAIL),
    }
    for key in ("space_id", "body_format", "page_size"):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="confluence",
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
        resolver.register(_TOKEN_REF, "tok-123")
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
    conn: ConfluenceConnector,
    ctx: RunContext,
    cfg: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    return [rec async for rec in conn.execute(ctx, cfg, plan)]


def _page(page_id: str, **extra: Any) -> dict[str, Any]:
    rec = {
        "id": page_id,
        "title": f"Page {page_id}",
        "version": {"createdAt": f"2026-01-0{page_id}T00:00:00Z"},
        "body": {"storage": {"value": f"<p>body {page_id}</p>", "representation": "storage"}},
        "_links": {"webui": f"/spaces/ENG/pages/{page_id}"},
    }
    rec.update(extra)
    return rec


# ---------------------------------------------------------------------------
# Contract-shape tests
# ---------------------------------------------------------------------------


class TestContract:
    async def test_is_a_connector_plugin(self) -> None:
        assert isinstance(ConfluenceConnector(), ConnectorPlugin)

    async def test_spec_declares_all_capabilities(self) -> None:
        pkg = await ConfluenceConnector().spec()
        assert pkg.name == "confluence"
        assert pkg.version == "0.1.0"
        names = {cap.name for cap in pkg.capabilities}
        assert names == {"sync_pages", "list_spaces", "get_page"}

    async def test_spec_sync_pages_advertises_pagination(self) -> None:
        pkg = await ConfluenceConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "sync_pages")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_spec_declares_pages_ingestion_corpus(self) -> None:
        pkg = await ConfluenceConnector().spec()
        assert len(pkg.ingestion) == 1
        spec = pkg.ingestion[0]
        assert spec.corpus == "pages"
        assert spec.capability == "sync_pages"
        assert spec.cursor_field == "updated_at"
        assert spec.doc_id_field == "id"

    async def test_spec_api_token_is_required_secret(self) -> None:
        pkg = await ConfluenceConnector().spec()
        by_name = {f.name: f for f in pkg.config_schema.fields}
        assert by_name["api_token"].type == "secret"
        assert by_name["api_token"].required is True

    async def test_validate_requires_https_base_url(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await ConfluenceConnector().validate(make_config(base_url="http://x"))

    async def test_validate_requires_email(self) -> None:
        with pytest.raises(ConfigError, match="email"):
            await ConfluenceConnector().validate(make_config(email="not-an-email"))

    async def test_validate_rejects_out_of_range_page_size(self) -> None:
        with pytest.raises(ConfigError, match="page_size"):
            await ConfluenceConnector().validate(make_config(page_size=5000))

    async def test_validate_requires_api_token_ref(self) -> None:
        cfg = ConnectionConfig(
            connector="confluence",
            connector_version="0.1.0",
            tenant="acme",
            values={"base_url": _BASE, "email": _EMAIL},
            secret_refs={},
        )
        with pytest.raises(ConfigError, match="api_token"):
            await ConfluenceConnector().validate(cfg)

    async def test_validate_accepts_good_config(self) -> None:
        await ConfluenceConnector().validate(make_config())

    async def test_discover_returns_static_catalog(self) -> None:
        cat = await ConfluenceConnector().discover(make_config(space_id="123"))
        assert cat["space_id"] == "123"
        names = {o["name"] for o in cat["objects"]}
        assert names == {"Space", "Page"}

    async def test_plan_sync_pages_uses_stable_plan_id(self) -> None:
        p1 = await ConfluenceConnector().plan(make_config(), "sync_pages", {})
        p2 = await ConfluenceConnector().plan(make_config(), "sync_pages", {})
        assert isinstance(p1, ExecutionPlan)
        assert p1.plan_id == p2.plan_id
        assert p1.hints["resumable"] is True

    async def test_plan_list_spaces_not_resumable(self) -> None:
        plan = await ConfluenceConnector().plan(make_config(), "list_spaces", {})
        assert plan.hints["resumable"] is False

    async def test_plan_get_page_requires_page_id(self) -> None:
        with pytest.raises(ConfigError, match="page_id"):
            await ConfluenceConnector().plan(make_config(), "get_page", {})

    async def test_plan_unknown_capability_is_terminal(self) -> None:
        with pytest.raises(ConfigError):
            await ConfluenceConnector().plan(make_config(), "delete_page", {})

    async def test_health_reports_healthy_on_good_config(self) -> None:
        report = await ConfluenceConnector().health(make_config())
        assert report.status is HealthStatus.HEALTHY

    async def test_health_reports_unhealthy_on_bad_config(self) -> None:
        report = await ConfluenceConnector().health(make_config(page_size=5000))
        assert report.status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (Basic auth header)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_basic_auth_header_encodes_email_and_token(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": []})])
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_pages", {})
        await _drain(conn, make_context(), cfg, plan)
        _url, _params, headers = http.get_calls[0]
        auth = headers["Authorization"]
        assert auth.startswith("Basic ")
        decoded = base64.b64decode(auth.removeprefix("Basic ")).decode()
        assert decoded == f"{_EMAIL}:tok-123"

    async def test_missing_resolver_raises_auth_error(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": []})])
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_pages", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Sync pages (cursor pagination + normalization)
# ---------------------------------------------------------------------------


class TestSyncPages:
    async def test_paginates_next_link_and_normalizes(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "results": [_page("1"), _page("2")],
                        "_links": {"next": "/wiki/api/v2/pages?cursor=abc&limit=2"},
                    },
                ),
                (200, {"results": [_page("3")], "_links": {}}),
            ]
        )
        conn = ConfluenceConnector(http=http)
        cfg = make_config(page_size=2)
        plan = await conn.plan(cfg, "sync_pages", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["1", "2", "3"]
        # Second GET followed the joined absolute next link.
        assert http.get_calls[1][0] == f"{_BASE}/wiki/api/v2/pages?cursor=abc&limit=2"
        # Normalization surfaces flat ingestion fields.
        first = rows[0]
        assert first["updated_at"] == "2026-01-01T00:00:00Z"
        assert first["body"] == "<p>body 1</p>"
        assert first["url"] == f"{_BASE}/wiki/spaces/ENG/pages/1"

    async def test_space_scope_sets_space_id_param(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"results": [_page("1")]})])
        conn = ConfluenceConnector(http=http)
        cfg = make_config(space_id="789")
        plan = await conn.plan(cfg, "sync_pages", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.get_calls[0][1]["space-id"] == "789"

    async def test_max_events_caps_emission(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"results": [_page(str(i)) for i in range(10)]})]
        )
        conn = ConfluenceConnector(http=http)
        cfg = make_config(page_size=10)
        plan = await conn.plan(cfg, "sync_pages", {"max_events": 4})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 4


# ---------------------------------------------------------------------------
# List spaces + get page
# ---------------------------------------------------------------------------


class TestReadTools:
    async def test_list_spaces_follows_next_link(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (
                    200,
                    {
                        "results": [{"id": "s1"}],
                        "_links": {"next": "/wiki/api/v2/spaces?cursor=z"},
                    },
                ),
                (200, {"results": [{"id": "s2"}], "_links": {}}),
            ]
        )
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_spaces", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["s1", "s2"]

    async def test_get_page_returns_single_object(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, _page("xyz"))])
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_page", {"page_id": "xyz"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 1
        assert rows[0]["id"] == "xyz"
        assert rows[0]["body"] == "<p>body xyz</p>"

    async def test_get_page_missing_raises_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_page", {"page_id": "nope"})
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
    async def test_get_status_maps_to_taxonomy(
        self, status: int, exc: type[Exception]
    ) -> None:
        http = FakeHTTPClient(get_status=status)
        conn = ConfluenceConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "sync_pages", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_record_trips_terminal_error(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"results": [_page("p1", **{POISON_MARKER: True})]})
            ]
        )
        conn = ConfluenceConnector(http=http)
        cfg = make_config(page_size=1)
        plan = await conn.plan(cfg, "sync_pages", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

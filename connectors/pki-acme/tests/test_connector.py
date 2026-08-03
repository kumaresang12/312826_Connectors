"""Unit tests for PkiAcmeConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches a CA.
The 9-method contract is exercised by ``TestContract``; API-key auth,
list pagination over a flexible envelope, get_certificate, the request/renew
action lane, the error taxonomy, and the poison path get their own classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_pki_acme import POISON_MARKER, HTTPResponse, PkiAcmeConnector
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

_BASE = "https://ca.example.com/api"
_KEY_REF = "vault://kv/data/tenants/acme/pki#api_key"
_CSR = (
    "-----BEGIN CERTIFICATE REQUEST-----\n"
    "MIIByjCCATMCAQAw\n"
    "-----END CERTIFICATE REQUEST-----"
)


class FakeHTTPClient:
    def __init__(
        self,
        *,
        get_responses: list[tuple[int, Any]] | None = None,
        get_status: int | None = None,
        post_response: tuple[int, Any] | None = None,
    ) -> None:
        self._get_responses = list(get_responses or [])
        self._get_status = get_status
        self._post_response = post_response or (200, {"id": "new"})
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
        self.gets.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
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
    return {"api_key": SecretRef(uri=_KEY_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": _BASE}
    for key in (
        "base_url", "certificates_path", "api_key_header", "api_key_prefix", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="pki-acme",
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
        resolver.register(_KEY_REF, "ca-secret")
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
    conn: PkiAcmeConnector,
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
        assert isinstance(PkiAcmeConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await PkiAcmeConnector().spec()
        assert pkg.name == "pki-acme"
        assert {c.name for c in pkg.capabilities} == {
            "list_certificates", "get_certificate",
            "request_certificate", "renew_certificate",
        }

    async def test_spec_list_paginates(self) -> None:
        pkg = await PkiAcmeConnector().spec()
        cap: Capability = next(
            c for c in pkg.capabilities if c.name == "list_certificates"
        )
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_api_key(self) -> None:
        with pytest.raises(ConfigError, match="api_key"):
            await PkiAcmeConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_https(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await PkiAcmeConnector().validate(make_config(base_url="http://x"))

    async def test_validate_accepts_good_config(self) -> None:
        await PkiAcmeConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await PkiAcmeConnector().discover(make_config())
        assert cat["objects"][0]["name"] == "Certificate"

    async def test_plan_get_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="certificate_id"):
            await PkiAcmeConnector().plan(make_config(), "get_certificate", {})

    async def test_plan_request_requires_pem_csr(self) -> None:
        with pytest.raises(ConfigError, match="csr"):
            await PkiAcmeConnector().plan(
                make_config(), "request_certificate", {"csr": "not-a-pem"}
            )

    async def test_plan_renew_requires_id(self) -> None:
        with pytest.raises(ConfigError, match="certificate_id"):
            await PkiAcmeConnector().plan(make_config(), "renew_certificate", {})

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await PkiAcmeConnector().plan(make_config(), "revoke", {})

    async def test_health(self) -> None:
        assert (await PkiAcmeConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await PkiAcmeConnector().health(make_config(base_url="http://x"))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_default_bearer_header(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "c1"}]})])
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["Authorization"] == "Bearer ca-secret"

    async def test_custom_header_and_prefix(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"data": [{"id": "c1"}]})])
        conn = PkiAcmeConnector(http=http)
        cfg = make_config(api_key_header="X-API-Key", api_key_prefix="")
        plan = await conn.plan(cfg, "list_certificates", {})
        await _drain(conn, make_context(), cfg, plan)
        assert http.gets[0]["headers"]["X-API-Key"] == "ca-secret"

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_list_paginates_by_cursor(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": "c1"}], "next_cursor": "n2"}),
                (200, {"data": [{"id": "c2"}]}),
            ]
        )
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["c1", "c2"]
        assert http.gets[1]["params"]["cursor"] == "n2"

    async def test_list_alt_envelope_and_status_filter(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"certificates": [{"id": "c9"}]})])
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {"status": "expiring"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["id"] for r in rows] == ["c9"]
        assert http.gets[0]["params"]["status"] == "expiring"

    async def test_list_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            get_responses=[
                (200, {"data": [{"id": f"c{i}"} for i in range(10)], "next_cursor": "n"})
            ]
        )
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {"max_events": 3})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 3

    async def test_get_certificate(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {"id": "c1", "serial": "AB"})])
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_certificate", {"certificate_id": "c1"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["serial"] == "AB"
        assert http.gets[0]["url"].endswith("/certificates/c1")

    async def test_get_certificate_empty_not_found(self) -> None:
        http = FakeHTTPClient(get_responses=[(200, {})])
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_certificate", {"certificate_id": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Actions (request / renew)
# ---------------------------------------------------------------------------


class TestActions:
    async def test_request_certificate_posts_csr(self) -> None:
        http = FakeHTTPClient(post_response=(201, {"id": "c-new", "status": "issued"}))
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "request_certificate",
            {"csr": _CSR, "profile": "server", "validity_days": 90,
             "subject_alt_names": ["api.acme.io"]},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        assert rows[0]["certificate"]["id"] == "c-new"
        body = http.posts[0]["json"]
        assert body["csr"] == _CSR
        assert body["profile"] == "server"
        assert body["subject_alt_names"] == ["api.acme.io"]

    async def test_renew_certificate_posts_to_renew_path(self) -> None:
        http = FakeHTTPClient(post_response=(200, {"id": "c1", "status": "renewed"}))
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "renew_certificate", {"certificate_id": "c1", "validity_days": 60}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["operation"] == "renew"
        assert http.posts[0]["url"].endswith("/certificates/c1/renew")
        assert http.posts[0]["json"]["validity_days"] == 60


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
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            get_responses=[(200, {"data": [{"id": "c1", POISON_MARKER: True}]})]
        )
        conn = PkiAcmeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "list_certificates", {})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

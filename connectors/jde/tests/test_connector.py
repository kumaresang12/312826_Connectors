"""Unit tests for JdeConnector.

Every test injects a fake ``HTTPClient`` so the connector never touches an AIS
server. The 9-method contract is exercised by ``TestContract``; the AIS
token-request flow, Data Service pagination over a flexible/nested envelope,
get_form, submit_form, the error taxonomy, and the poison path get their own
classes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_connector_jde import POISON_MARKER, HTTPResponse, JdeConnector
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

_BASE = "https://ais.example.com"
_PW_REF = "vault://kv/data/tenants/acme/jde#password"
_TOKEN_BODY = {"userInfo": {"token": "AIS-TOKEN-123"}}


class FakeHTTPClient:
    """Deterministic AIS fake. First POST = tokenrequest; rest = service calls."""

    def __init__(
        self,
        *,
        service_responses: list[tuple[int, Any]] | None = None,
        service_status: int | None = None,
        token_status: int = 200,
        token_body: dict[str, Any] | None = None,
    ) -> None:
        self._responses = list(service_responses or [])
        self._service_status = service_status
        self._token_status = token_status
        self._token_body = token_body if token_body is not None else dict(_TOKEN_BODY)
        self.posts: list[dict[str, Any]] = []
        self._idx = 0
        self._token_issued = False

    async def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> HTTPResponse:
        self.posts.append({"url": url, "json": json, "headers": dict(headers or {})})
        if not self._token_issued:
            self._token_issued = True
            if self._token_status != 200:
                return HTTPResponse(self._token_status, {})
            return HTTPResponse(200, self._token_body)
        if self._service_status is not None:
            return HTTPResponse(self._service_status, {})
        if self._idx >= len(self._responses):
            return HTTPResponse(200, {"rowset": []})
        status, body = self._responses[self._idx]
        self._idx += 1
        return HTTPResponse(status, body)


def _refs() -> dict[str, SecretRef]:
    return {"password": SecretRef(uri=_PW_REF)}


def make_config(**overrides: Any) -> ConnectionConfig:
    values: dict[str, Any] = {"base_url": _BASE, "username": "cf_svc"}
    for key in (
        "base_url", "username", "device_name",
        "token_path", "dataservice_path", "formservice_path", "page_size",
    ):
        if key in overrides:
            values[key] = overrides.pop(key)
    secret_refs = overrides.pop("secret_refs", _refs())
    return ConnectionConfig(
        connector="jde",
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
        resolver.register(_PW_REF, "pw!")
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
    conn: JdeConnector,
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
        assert isinstance(JdeConnector(), ConnectorPlugin)

    async def test_spec_declares_capabilities(self) -> None:
        pkg = await JdeConnector().spec()
        assert pkg.name == "jde"
        assert {c.name for c in pkg.capabilities} == {
            "query_table", "get_form", "submit_form"
        }

    async def test_spec_query_paginates(self) -> None:
        pkg = await JdeConnector().spec()
        cap: Capability = next(c for c in pkg.capabilities if c.name == "query_table")
        assert cap.mode is CapabilityMode.BATCH
        assert any(t.value == "pagination" for t in cap.traits)

    async def test_validate_requires_password(self) -> None:
        with pytest.raises(ConfigError, match="password"):
            await JdeConnector().validate(make_config(secret_refs={}))

    async def test_validate_requires_https(self) -> None:
        with pytest.raises(ConfigError, match="base_url"):
            await JdeConnector().validate(make_config(base_url="http://x"))

    async def test_validate_requires_username(self) -> None:
        with pytest.raises(ConfigError, match="username"):
            await JdeConnector().validate(make_config(username=""))

    async def test_validate_accepts_good_config(self) -> None:
        await JdeConnector().validate(make_config())

    async def test_discover_objects(self) -> None:
        cat = await JdeConnector().discover(make_config())
        assert {o["name"] for o in cat["objects"]} == {"Table", "Form"}

    async def test_plan_query_requires_table(self) -> None:
        with pytest.raises(ConfigError, match="table"):
            await JdeConnector().plan(make_config(), "query_table", {})

    async def test_plan_form_requires_name(self) -> None:
        with pytest.raises(ConfigError, match="form_name"):
            await JdeConnector().plan(make_config(), "get_form", {})

    async def test_plan_submit_rejects_non_object_fsr(self) -> None:
        with pytest.raises(ConfigError, match="fsr"):
            await JdeConnector().plan(
                make_config(), "submit_form", {"form_name": "F", "fsr": "no"}
            )

    async def test_plan_unknown_capability(self) -> None:
        with pytest.raises(ConfigError):
            await JdeConnector().plan(make_config(), "drop_table", {})

    async def test_health(self) -> None:
        assert (await JdeConnector().health(make_config())).status is (
            HealthStatus.HEALTHY
        )
        assert (
            await JdeConnector().health(make_config(username=""))
        ).status is HealthStatus.UNHEALTHY


# ---------------------------------------------------------------------------
# Auth (token flow)
# ---------------------------------------------------------------------------


class TestAuth:
    async def test_token_request_then_token_in_body(self) -> None:
        http = FakeHTTPClient(service_responses=[(200, {"rowset": [{"AN8": 1}]})])
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        await _drain(conn, make_context(), cfg, plan)
        token_call = http.posts[0]
        assert token_call["url"].endswith("/jderest/v2/tokenrequest")
        assert token_call["json"]["password"] == "pw!"
        # service call carries the token in the body
        assert http.posts[1]["json"]["token"] == "AIS-TOKEN-123"

    async def test_token_flat_shape_supported(self) -> None:
        http = FakeHTTPClient(
            service_responses=[(200, {"rowset": [{"AN8": 1}]})],
            token_body={"token": "FLAT-TOKEN"},
        )
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        await _drain(conn, make_context(), cfg, plan)
        assert http.posts[1]["json"]["token"] == "FLAT-TOKEN"

    async def test_no_token_in_response_raises_auth(self) -> None:
        http = FakeHTTPClient(token_body={"userInfo": {}})
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)

    async def test_missing_resolver_raises_auth(self) -> None:
        http = FakeHTTPClient()
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(with_resolver=False), cfg, plan)

    async def test_token_endpoint_error_maps_auth(self) -> None:
        http = FakeHTTPClient(token_status=401)
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        with pytest.raises(AuthError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestReads:
    async def test_query_table_paginates_by_sequence(self) -> None:
        http = FakeHTTPClient(
            service_responses=[
                (200, {"rowset": [{"AN8": i} for i in range(100)], "moreRecords": True}),
                (200, {"rowset": [{"AN8": 100}], "moreRecords": False}),
            ]
        )
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 101
        # second service call advances sequenceNumber by the first page size
        assert http.posts[2]["json"]["sequenceNumber"] == 100

    async def test_query_table_nested_envelope(self) -> None:
        http = FakeHTTPClient(
            service_responses=[
                (
                    200,
                    {
                        "fs_DATABROWSE_F0101": {
                            "data": {"gridData": {"rowset": [{"AN8": 7}]}}
                        },
                        "moreRecords": False,
                    },
                )
            ]
        )
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert [r["AN8"] for r in rows] == [7]

    async def test_query_table_max_events_caps(self) -> None:
        http = FakeHTTPClient(
            service_responses=[
                (200, {"rowset": [{"AN8": i} for i in range(100)], "moreRecords": True})
            ]
        )
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101", "max_events": 4})
        rows = await _drain(conn, make_context(), cfg, plan)
        assert len(rows) == 4

    async def test_get_form_returns_body(self) -> None:
        http = FakeHTTPClient(service_responses=[(200, {"fs_P01012": {"title": "ok"}})])
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg, "get_form", {"form_name": "P01012_W01012B"}
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["fs_P01012"]["title"] == "ok"

    async def test_get_form_empty_is_not_found(self) -> None:
        http = FakeHTTPClient(service_responses=[(200, {})])
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "get_form", {"form_name": "missing"})
        with pytest.raises(NotFoundError):
            await _drain(conn, make_context(), cfg, plan)


# ---------------------------------------------------------------------------
# submit_form (action)
# ---------------------------------------------------------------------------


class TestSubmit:
    async def test_submit_form_posts_payload(self) -> None:
        http = FakeHTTPClient(service_responses=[(200, {"returnCode": "0"})])
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(
            cfg,
            "submit_form",
            {"form_name": "P01012_W01012B", "fsr": {"formActions": [{"id": 1}]}},
        )
        rows = await _drain(conn, make_context(), cfg, plan)
        assert rows[0]["ok"] is True
        submit_call = http.posts[1]
        assert submit_call["json"]["formName"] == "P01012_W01012B"
        assert submit_call["json"]["formActions"] == [{"id": 1}]
        assert submit_call["json"]["token"] == "AIS-TOKEN-123"

    async def test_submit_form_server_error_transient(self) -> None:
        http = FakeHTTPClient(service_status=503)
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "submit_form", {"form_name": "F", "fsr": {}})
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
        http = FakeHTTPClient(service_status=status)
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        with pytest.raises(exc):
            await _drain(conn, make_context(), cfg, plan)

    async def test_poison_trips_terminal(self) -> None:
        http = FakeHTTPClient(
            service_responses=[
                (200, {"rowset": [{"AN8": 1, POISON_MARKER: True}], "moreRecords": False})
            ]
        )
        conn = JdeConnector(http=http)
        cfg = make_config()
        plan = await conn.plan(cfg, "query_table", {"table": "F0101"})
        with pytest.raises(TerminalError):
            await _drain(conn, make_context(), cfg, plan)

"""Tests for the control-plane bridge dispatcher + composition root.

The bridge turns an MCP ``tools/call`` into a control-plane ``:execute``
followed by polling ``GET /v1/runs/{id}`` until terminal. We drive it
with an ``httpx.MockTransport`` so the whole path is deterministic and
offline.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from northbound_mcp.composition import build_catalog, build_dispatcher
from northbound_mcp.control_plane_dispatch import ControlPlaneBridgeDispatcher
from northbound_mcp.settings import Settings
from runtime_worker import RunRequest


def _run_request(
    *,
    connector: str = "github",
    capability: str = "list_issues",
    input: dict | None = None,
) -> RunRequest:
    now = datetime.now(UTC)
    return RunRequest(
        run_id="mcp-test-1",
        tenant="dev",
        connector=connector,
        connector_version="0.2.0",
        capability=capability,
        config_values={},
        secret_refs={},
        input={"state": "open"} if input is None else input,
        idempotency_key="mcp-idem-1",
        trace_id="mcp-trace-1",
        deadline=now + timedelta(seconds=300),
        attempt=1,
    )


def _factory(handler):
    def make() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://control-plane"
        )

    return make


def _dispatcher(handler, **kwargs) -> ControlPlaneBridgeDispatcher:
    return ControlPlaneBridgeDispatcher(
        base_url="http://control-plane",
        connection_names={("dev", "github"): "github-public"},
        poll_interval_seconds=0.01,
        timeout_seconds=2.0,
        client_factory=_factory(handler),
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_path_resolves_executes_and_returns_records() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/connectors" and request.method == "GET":
            # The bridge must scope the lookup to the right connector+tenant.
            seen["list_params"] = dict(request.url.params)
            return httpx.Response(200, json=[{"id": "iid-1", "name": "github-public"}])
        if path == "/v1/connectors/iid-1:execute" and request.method == "POST":
            seen["exec_principal"] = request.headers.get("x-cf-principal")
            seen["exec_body"] = request.read().decode()
            return httpx.Response(200, json={"run_id": "cp-run-1", "status": "pending"})
        if path == "/v1/runs/cp-run-1" and request.method == "GET":
            return httpx.Response(
                200, json={"status": "succeeded", "records": [{"number": 1}]}
            )
        return httpx.Response(404, json={"detail": f"unexpected {request.method} {path}"})

    result = await _dispatcher(handler).dispatch(_run_request())

    assert result.ok is True
    assert result.run_id == "cp-run-1"
    assert result.records == ({"number": 1},)
    # Lookup was scoped, and the audit principal encodes the tool.
    assert seen["list_params"] == {"package_name": "github", "tenant_id": "dev"}
    assert seen["exec_principal"] == "spiffe://mcp/github/list_issues"
    assert '"capability":"list_issues"' in str(seen["exec_body"]).replace(" ", "")


@pytest.mark.asyncio
async def test_control_token_is_sent_as_bearer_on_every_call() -> None:
    """In Keycloak mode the bridge must present its service PAT on the
    list / execute / poll calls, alongside ``x-cf-principal`` for audit."""
    auths: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auths[f"{request.method} {path}"] = request.headers.get("authorization")
        if path == "/v1/connectors" and request.method == "GET":
            return httpx.Response(200, json=[{"id": "iid-1", "name": "github-public"}])
        if path == "/v1/connectors/iid-1:execute":
            return httpx.Response(200, json={"run_id": "cp-run-1"})
        if path == "/v1/runs/cp-run-1":
            return httpx.Response(200, json={"status": "succeeded", "records": []})
        return httpx.Response(404)

    result = await _dispatcher(handler, control_token="cfp_secret").dispatch(
        _run_request()
    )

    assert result.ok is True
    assert auths["GET /v1/connectors"] == "Bearer cfp_secret"
    assert auths["POST /v1/connectors/iid-1:execute"] == "Bearer cfp_secret"
    assert auths["GET /v1/runs/cp-run-1"] == "Bearer cfp_secret"


@pytest.mark.asyncio
async def test_unmapped_connector_is_not_exposed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - unused
        return httpx.Response(500)

    # A connector with no whitelist mapping never touches the network.
    result = await _dispatcher(handler).dispatch(_run_request(connector="salesforce-orders"))
    assert result.ok is False
    assert result.error_type == "CapabilityNotExposed"


@pytest.mark.asyncio
async def test_connection_not_found_returns_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/connectors":
            # Mapped name isn't among the tenant's connections.
            return httpx.Response(200, json=[{"id": "x", "name": "some-other"}])
        return httpx.Response(500)

    result = await _dispatcher(handler).dispatch(_run_request())
    assert result.ok is False
    assert result.error_type == "ConnectionNotFound"


@pytest.mark.asyncio
async def test_failed_run_maps_to_dispatch_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/connectors":
            return httpx.Response(200, json=[{"id": "iid-1", "name": "github-public"}])
        if path == "/v1/connectors/iid-1:execute":
            return httpx.Response(200, json={"run_id": "cp-run-2"})
        if path == "/v1/runs/cp-run-2":
            return httpx.Response(
                200,
                json={
                    "status": "failed",
                    "records": [],
                    "error_type": "RetryableError",
                    "error_message": "rate limited",
                },
            )
        return httpx.Response(404)

    result = await _dispatcher(handler).dispatch(_run_request())
    assert result.ok is False
    assert result.error_type == "RetryableError"
    assert result.error_message == "rate limited"


@pytest.mark.asyncio
async def test_poll_times_out_when_run_never_terminal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/connectors":
            return httpx.Response(200, json=[{"id": "iid-1", "name": "github-public"}])
        if path == "/v1/connectors/iid-1:execute":
            return httpx.Response(200, json={"run_id": "cp-run-3"})
        if path == "/v1/runs/cp-run-3":
            return httpx.Response(200, json={"status": "pending", "records": []})
        return httpx.Response(404)

    disp = _dispatcher(handler)
    disp.timeout_seconds = 0.05
    result = await disp.dispatch(_run_request())
    assert result.ok is False
    assert result.error_type == "Timeout"


# ---------------------------------------------------------------------------
# B-D1 — Connection Handle resolution (§2.3 / §2.4 selection rules)
# ---------------------------------------------------------------------------


def _two_s3_handler(seen: dict[str, object]):
    """A control-plane stub with two exposed S3 connections (prod + eu)."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/connectors" and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {"id": "iid-prod", "name": "aws-s3-prod", "handle": "cxn_prod"},
                    {"id": "iid-eu", "name": "aws-s3-eu", "handle": "cxn_eu"},
                ],
            )
        if path.endswith(":execute") and request.method == "POST":
            seen["exec_path"] = path
            seen["exec_body"] = request.read().decode()
            return httpx.Response(200, json={"run_id": "cp-run-eu", "status": "pending"})
        if path == "/v1/runs/cp-run-eu" and request.method == "GET":
            return httpx.Response(200, json={"status": "succeeded", "records": [{"key": "x"}]})
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    return handler


def _s3_dispatcher(handler, *, exposed: str) -> ControlPlaneBridgeDispatcher:
    return ControlPlaneBridgeDispatcher(
        base_url="http://control-plane",
        connection_names={("dev", "aws-s3"): exposed},
        poll_interval_seconds=0.01,
        timeout_seconds=2.0,
        client_factory=_factory(handler),
    )


@pytest.mark.asyncio
async def test_connection_handle_selects_instance_and_is_stripped() -> None:
    seen: dict[str, object] = {}
    disp = _s3_dispatcher(_two_s3_handler(seen), exposed="aws-s3-prod,aws-s3-eu")
    req = _run_request(
        connector="aws-s3",
        capability="list_objects",
        input={"connection": "cxn_eu", "max_keys": 5},
    )
    result = await disp.dispatch(req)

    assert result.ok is True
    # Resolved to the EU instance by handle …
    assert seen["exec_path"] == "/v1/connectors/iid-eu:execute"
    # … and the routing `connection` arg was stripped from connector input.
    body = str(seen["exec_body"]).replace(" ", "")
    assert '"connection"' not in body
    assert '"max_keys":5' in body


@pytest.mark.asyncio
async def test_connection_name_alias_resolves() -> None:
    seen: dict[str, object] = {}
    disp = _s3_dispatcher(_two_s3_handler(seen), exposed="aws-s3-prod,aws-s3-eu")
    req = _run_request(
        connector="aws-s3", capability="list_objects", input={"connection": "aws-s3-eu"}
    )
    result = await disp.dispatch(req)
    assert result.ok is True
    assert seen["exec_path"] == "/v1/connectors/iid-eu:execute"


@pytest.mark.asyncio
async def test_missing_handle_returns_connection_not_found() -> None:
    disp = _s3_dispatcher(_two_s3_handler({}), exposed="aws-s3-prod,aws-s3-eu")
    req = _run_request(
        connector="aws-s3", capability="list_objects", input={"connection": "cxn_other"}
    )
    result = await disp.dispatch(req)
    assert result.ok is False
    assert result.error_type == "ConnectionNotFound"


@pytest.mark.asyncio
async def test_multiple_exposed_without_handle_requires_one() -> None:
    disp = _s3_dispatcher(_two_s3_handler({}), exposed="aws-s3-prod,aws-s3-eu")
    req = _run_request(connector="aws-s3", capability="list_objects", input={})
    result = await disp.dispatch(req)
    assert result.ok is False
    assert result.error_type == "ConnectionHandleRequired"
    # The error names the valid handles so the agent can pick one.
    assert "cxn_prod" in (result.error_message or "")
    assert "cxn_eu" in (result.error_message or "")


@pytest.mark.asyncio
async def test_single_exposed_without_handle_still_works() -> None:
    # Backward-compat: one exposed connection, no arg → today's behaviour.
    seen: dict[str, object] = {}
    disp = _s3_dispatcher(_two_s3_handler(seen), exposed="aws-s3-eu")
    req = _run_request(connector="aws-s3", capability="list_objects", input={})
    result = await disp.dispatch(req)
    assert result.ok is True
    assert seen["exec_path"] == "/v1/connectors/iid-eu:execute"


# ---------------------------------------------------------------------------
# Composition root
# ---------------------------------------------------------------------------


def test_catalog_is_empty_by_default() -> None:
    assert build_catalog(Settings()).entries == ()


def test_seed_github_exposes_read_tools() -> None:
    catalog = build_catalog(Settings(seed_github=True))
    names = {e.tool_name() for e in catalog.entries}
    assert names == {
        "github__list_issues",
        "github__list_pull_requests",
        "github__list_commits",
        "github__get_issue",
        "github__get_repo",
    }
    # get_issue requires a number; get_repo takes no input.
    by_name = {e.tool_name(): e for e in catalog.entries}
    assert by_name["github__get_issue"].input_schema.get("required") == ["number"]


def test_dispatcher_none_without_control_plane_url() -> None:
    assert build_dispatcher(Settings(seed_github=True)) is None


def test_dispatcher_built_when_control_plane_url_set() -> None:
    disp = build_dispatcher(
        Settings(seed_github=True, control_plane_url="http://cp:8080")
    )
    assert isinstance(disp, ControlPlaneBridgeDispatcher)
    assert disp.connection_names == {("dev", "github"): "github-public"}

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from cf_client import AsyncClient, CfConnectionNotFound, CfExecutionError

Handler = Callable[[httpx.Request], httpx.Response]


def _conn_row() -> dict:
    return {
        "id": "c1",
        "tenant_id": "dev",
        "name": "acme",
        "package_name": "fake",
        "package_version": "1.0.0",
        "config": {"base_url": "https://x", "token": "vault://secret/data/x#token"},
    }


def _make_handler(run_snapshots: list[dict]) -> Handler:
    """Build a stateful control-plane stub. ``run_snapshots`` is the sequence
    of ``GET /v1/runs/r1`` responses (last one repeats if polled again)."""
    state = {"runs": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        if method == "GET" and path == "/v1/connectors/c1":
            return httpx.Response(200, json=_conn_row())
        if method == "GET" and path.startswith("/v1/connectors/") and ":" not in path:
            return httpx.Response(404, json={"title": "not found"})
        if method == "GET" and path == "/v1/connectors":
            return httpx.Response(200, json=[_conn_row()])
        if method == "POST" and path == "/v1/connectors/c1:execute":
            return httpx.Response(
                200,
                json={"run_id": "r1", "status": "pending", "instance_id": "c1"},
            )
        if method == "GET" and path == "/v1/runs/r1":
            idx = min(state["runs"], len(run_snapshots) - 1)
            state["runs"] += 1
            snapshot = {"id": "r1", **run_snapshots[idx]}
            return httpx.Response(200, json=snapshot)
        return httpx.Response(500, json={"title": "unexpected", "detail": f"{method} {path}"})

    return handler


def _client(handler: Handler, **kw) -> AsyncClient:
    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url="http://cp", transport=httpx.MockTransport(handler))

    return AsyncClient("http://cp", tenant="dev", http_factory=factory, **kw)


async def test_remote_execute_polls_until_success() -> None:
    handler = _make_handler(
        [
            {"status": "running"},
            {"status": "succeeded", "records": [{"a": 1}, {"a": 2}]},
        ]
    )
    cf = _client(handler)
    result = await cf.execute("c1", "list_things", {"limit": 5}, poll_interval=0.0)
    assert result.ok
    assert result.run_id == "r1"
    assert [r["a"] for r in result] == [1, 2]


async def test_remote_execute_failure_raises_with_error_trail() -> None:
    handler = _make_handler(
        [{"status": "failed", "error_type": "TerminalError", "error_message": "boom"}]
    )
    cf = _client(handler)
    with pytest.raises(CfExecutionError) as excinfo:
        await cf.execute("c1", "list_things", {}, poll_interval=0.0)
    assert excinfo.value.status == "failed"
    assert excinfo.value.error_type == "TerminalError"
    assert excinfo.value.run_id == "r1"


async def test_resolve_by_name_falls_back_to_list() -> None:
    handler = _make_handler([{"status": "succeeded", "records": []}])
    cf = _client(handler)
    info = await cf.resolve("acme")
    assert info.id == "c1"
    assert info.config_values == {"base_url": "https://x"}
    assert info.secret_refs == {"token": "vault://secret/data/x#token"}


async def test_resolve_missing_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/connectors":
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"title": "not found"})

    cf = _client(handler)
    with pytest.raises(CfConnectionNotFound):
        await cf.resolve("ghost")


async def test_connections_lists() -> None:
    handler = _make_handler([{"status": "succeeded", "records": []}])
    cf = _client(handler)
    conns = await cf.connections()
    assert [c.name for c in conns] == ["acme"]

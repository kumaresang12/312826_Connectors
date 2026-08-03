"""Tests for GET /v1/runs/{run_id}."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from northbound_rest import InMemoryRunRegistry, RunView
from northbound_rest.registry import utcnow

@pytest.mark.asyncio
async def test_get_run_returns_view(client: AsyncClient) -> None:
    # First dispatch a run so the registry has it.
    dispatched = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "run-view-key"},
        json={"input": {}},
    )
    run_id = dispatched.json()["run_id"]

    resp = await client.get(f"/v1/runs/{run_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == run_id
    assert body["status"] == "pending"
    assert body["records"] == []


@pytest.mark.asyncio
async def test_get_run_missing_returns_404(client: AsyncClient) -> None:
    resp = await client.get("/v1/runs/run-does-not-exist")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_registry_update_reflects_in_view(client: AsyncClient) -> None:
    dispatched = await client.post(
        "/v1/connections/conn-shopify-1/actions/list_orders",
        headers={"Idempotency-Key": "update-key"},
        json={"input": {}},
    )
    run_id = dispatched.json()["run_id"]

    # Directly mutate the registry — simulating a worker completing.
    registry: InMemoryRunRegistry = client._transport.app.state.registry  # type: ignore[attr-defined]
    current = await registry.get(run_id)
    assert current is not None
    finished = current.model_copy(
        update={
            "status": "succeeded",
            "records": [{"id": 1}, {"id": 2}],
            "finished_at": utcnow(),
        },
    )
    await registry.update(finished)

    resp = await client.get(f"/v1/runs/{run_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "succeeded"
    assert body["records"] == [{"id": 1}, {"id": 2}]
    assert body["finished_at"] is not None


def test_run_view_status_pattern() -> None:
    # Guard the enum-like contract the router relies on.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RunView(
            run_id="r1",
            status="weird",  # not in {pending, running, succeeded, failed}
            tenant="acme",
            connection_id="c1",
            capability="list_orders",
            idempotency_key="k",
            created_at=utcnow(),
        )

"""Tests for the ``/v1/connections`` admin router.

Uses the in-memory resolver wired by ``conftest.app`` (seeded with
``conn-shopify-1``). Verifies register-on-create, listing, delete, and
that a freshly-registered connection is immediately dispatchable.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_create_connection(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/connections",
        json={
            "connection_id": "conn-new",
            "tenant": "acme",
            "connector": "stripe",
            "connector_version": "2.0.0",
            "config_values": {"account": "acct_123"},
            "secret_refs": {"api_key": "vault://kv/acme/stripe#api_key"},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["connection_id"] == "conn-new"
    assert body["connector"] == "stripe"
    # config_values is intentionally not echoed (may hold secret aliases).
    assert "config_values" not in body
    assert body["secret_refs"] == ["api_key"]


@pytest.mark.asyncio
async def test_create_is_idempotent_upsert(client: AsyncClient) -> None:
    payload = {
        "connection_id": "conn-up",
        "tenant": "acme",
        "connector": "stripe",
        "connector_version": "1.0.0",
    }
    assert (await client.post("/v1/connections", json=payload)).status_code == 201
    payload["connector_version"] = "9.9.9"
    assert (await client.post("/v1/connections", json=payload)).status_code == 201

    listed = (await client.get("/v1/connections")).json()
    matches = [c for c in listed if c["connection_id"] == "conn-up"]
    assert len(matches) == 1
    assert matches[0]["connector_version"] == "9.9.9"


@pytest.mark.asyncio
async def test_list_includes_seeded(client: AsyncClient) -> None:
    listed = (await client.get("/v1/connections")).json()
    assert any(c["connection_id"] == "conn-shopify-1" for c in listed)


@pytest.mark.asyncio
async def test_delete_connection(client: AsyncClient) -> None:
    assert (await client.delete("/v1/connections/conn-shopify-1")).status_code == 204
    # Second delete -> 404 problem+json.
    resp = await client.delete("/v1/connections/conn-shopify-1")
    assert resp.status_code == 404
    assert resp.json()["code"] == "connection_not_found"


@pytest.mark.asyncio
async def test_created_connection_is_dispatchable(client: AsyncClient) -> None:
    await client.post(
        "/v1/connections",
        json={
            "connection_id": "conn-dispatch",
            "tenant": "acme",
            "connector": "shopify",
            "connector_version": "1.0.0",
        },
    )
    resp = await client.post(
        "/v1/connections/conn-dispatch/actions/sync_orders",
        headers={"Idempotency-Key": "idem-1"},
        json={"input": {}},
    )
    assert resp.status_code == 202
    assert resp.json()["connection_id"] == "conn-dispatch"


@pytest.mark.asyncio
async def test_invalid_connection_id_rejected(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/connections",
        json={
            "connection_id": "bad id with spaces!",
            "tenant": "acme",
            "connector": "stripe",
            "connector_version": "1.0.0",
        },
    )
    assert resp.status_code == 422

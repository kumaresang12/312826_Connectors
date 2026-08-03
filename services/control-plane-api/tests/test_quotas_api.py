"""Tests for the ``/v1/tenants/{tenant_id}/quota`` router (Phase 5.2)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


TENANT = "acme"


@pytest.fixture
async def tenant(client: AsyncClient) -> str:
    resp = await client.post(
        "/v1/tenants",
        json={"id": TENANT, "display_name": "Acme"},
    )
    assert resp.status_code == 201, resp.text
    return TENANT


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


async def test_get_quota_empty_returns_empty_snapshot(
    client: AsyncClient, tenant: str
) -> None:
    resp = await client.get(f"/v1/tenants/{tenant}/quota")
    assert resp.status_code == 200
    assert resp.json() == {"default": None, "connectors": {}}


async def test_get_quota_unknown_tenant_404(client: AsyncClient) -> None:
    resp = await client.get("/v1/tenants/unknown/quota")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Writes \u2014 default
# ---------------------------------------------------------------------------


async def test_put_default_then_get(client: AsyncClient, tenant: str) -> None:
    resp = await client.put(
        f"/v1/tenants/{tenant}/quota",
        json={"capacity": 20.0, "refill_rate": 5.0},
    )
    assert resp.status_code == 200
    assert resp.json() == {"capacity": 20.0, "refill_rate": 5.0}

    resp = await client.get(f"/v1/tenants/{tenant}/quota")
    body = resp.json()
    assert body["default"] == {"capacity": 20.0, "refill_rate": 5.0}
    assert body["connectors"] == {}


async def test_put_default_rejects_non_positive(
    client: AsyncClient, tenant: str
) -> None:
    resp = await client.put(
        f"/v1/tenants/{tenant}/quota",
        json={"capacity": 0.0, "refill_rate": 5.0},
    )
    assert resp.status_code == 422


async def test_put_default_unknown_tenant_404(client: AsyncClient) -> None:
    resp = await client.put(
        "/v1/tenants/unknown/quota",
        json={"capacity": 1.0, "refill_rate": 1.0},
    )
    assert resp.status_code == 404


async def test_delete_default(client: AsyncClient, tenant: str) -> None:
    await client.put(
        f"/v1/tenants/{tenant}/quota",
        json={"capacity": 20.0, "refill_rate": 5.0},
    )
    resp = await client.delete(f"/v1/tenants/{tenant}/quota")
    assert resp.status_code == 204

    # Second delete: nothing to remove.
    resp = await client.delete(f"/v1/tenants/{tenant}/quota")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Writes \u2014 per-connector
# ---------------------------------------------------------------------------


async def test_per_connector_upsert_and_snapshot(
    client: AsyncClient, tenant: str
) -> None:
    await client.put(
        f"/v1/tenants/{tenant}/quota",
        json={"capacity": 20.0, "refill_rate": 5.0},
    )
    resp = await client.put(
        f"/v1/tenants/{tenant}/quota/salesforce",
        json={"capacity": 5.0, "refill_rate": 1.0},
    )
    assert resp.status_code == 200

    resp = await client.get(f"/v1/tenants/{tenant}/quota")
    body = resp.json()
    assert body["default"] == {"capacity": 20.0, "refill_rate": 5.0}
    assert body["connectors"] == {
        "salesforce": {"capacity": 5.0, "refill_rate": 1.0}
    }


async def test_per_connector_delete(client: AsyncClient, tenant: str) -> None:
    await client.put(
        f"/v1/tenants/{tenant}/quota/salesforce",
        json={"capacity": 5.0, "refill_rate": 1.0},
    )
    resp = await client.delete(f"/v1/tenants/{tenant}/quota/salesforce")
    assert resp.status_code == 204
    resp = await client.delete(f"/v1/tenants/{tenant}/quota/salesforce")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Audit-log side effects
# ---------------------------------------------------------------------------


async def test_put_appends_audit_row(client: AsyncClient, tenant: str) -> None:
    await client.put(
        f"/v1/tenants/{tenant}/quota",
        json={"capacity": 20.0, "refill_rate": 5.0},
    )
    resp = await client.get("/v1/audit")
    assert resp.status_code == 200
    rows = resp.json()["items"]
    matching = [r for r in rows if r["action"] == "quota.set"]
    assert matching, f"no quota.set audit row in {rows}"
    entry = matching[-1]
    assert entry["resource_type"] == "tenant.quota"
    assert entry["resource_id"] == tenant
    assert entry["detail"]["scope"] == "default"
    assert entry["detail"]["capacity"] == 20.0


async def test_delete_appends_audit_row(client: AsyncClient, tenant: str) -> None:
    await client.put(
        f"/v1/tenants/{tenant}/quota/salesforce",
        json={"capacity": 5.0, "refill_rate": 1.0},
    )
    await client.delete(f"/v1/tenants/{tenant}/quota/salesforce")
    resp = await client.get("/v1/audit")
    rows = resp.json()["items"]
    deletes = [r for r in rows if r["action"] == "quota.delete"]
    assert deletes, rows
    entry = deletes[-1]
    assert entry["resource_type"] == "tenant.quota"
    assert entry["resource_id"] == f"{tenant}/salesforce"
    assert entry["detail"]["scope"] == "connector"
    assert entry["detail"]["connector"] == "salesforce"
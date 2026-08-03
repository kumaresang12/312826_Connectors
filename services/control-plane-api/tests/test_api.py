"""HTTP integration tests for the control-plane API.

Uses the in-process `InMemoryRepository` and `AllowAllOPAClient`, so
these run offline in <1s.
"""

from __future__ import annotations

from typing import Any

import pytest
from cf_core import ConfigField
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "control-plane-api"


async def test_openapi_documents_all_v1_routes(client: AsyncClient) -> None:
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    paths = resp.json()["paths"].keys()
    assert "/v1/tenants" in paths
    assert "/v1/rbac/roles" in paths
    assert "/v1/rbac/bindings" in paths
    assert "/v1/packages" in paths
    assert "/v1/packages/{name}/versions" in paths
    assert "/v1/secrets/refs" in paths
    assert "/v1/policies/evaluate" in paths


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------


async def test_create_and_list_tenant(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/tenants", json={"id": "acme", "display_name": "ACME Corp"}
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["id"] == "acme"

    listed = (await client.get("/v1/tenants")).json()
    assert [t["id"] for t in listed] == ["acme"]


async def test_duplicate_tenant_conflicts(client: AsyncClient) -> None:
    payload = {"id": "acme", "display_name": "ACME"}
    assert (await client.post("/v1/tenants", json=payload)).status_code == 201
    assert (await client.post("/v1/tenants", json=payload)).status_code == 409


async def test_tenant_id_pattern_is_enforced(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/tenants", json={"id": "Bad ID!", "display_name": "x"}
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------


async def test_create_role_and_binding(client: AsyncClient) -> None:
    assert (
        await client.post("/v1/tenants", json={"id": "acme", "display_name": "ACME"})
    ).status_code == 201

    role_resp = await client.post(
        "/v1/rbac/roles",
        json={"id": "operator", "permissions": ["packages:read"]},
    )
    assert role_resp.status_code == 201

    bind_resp = await client.post(
        "/v1/rbac/bindings",
        json={
            "tenant_id": "acme",
            "principal": "spiffe://acme/ns/default/sa/pipeline",
            "role_id": "operator",
        },
    )
    assert bind_resp.status_code == 201

    # Duplicate binding is a 409.
    dup = await client.post(
        "/v1/rbac/bindings",
        json={
            "tenant_id": "acme",
            "principal": "spiffe://acme/ns/default/sa/pipeline",
            "role_id": "operator",
        },
    )
    assert dup.status_code == 409

    # Missing tenant is a 404.
    missing_tenant = await client.post(
        "/v1/rbac/bindings",
        json={"tenant_id": "ghost", "principal": "spiffe://x", "role_id": "operator"},
    )
    assert missing_tenant.status_code == 404


# ---------------------------------------------------------------------------
# Packages
# ---------------------------------------------------------------------------


def _upload_body(manifest: Any) -> dict[str, Any]:
    return {"manifest": manifest.model_dump(mode="json")}


async def test_upload_first_package_version(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory(version="1.0.0")
    resp = await client.post("/v1/packages", json=_upload_body(manifest))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["breaking"] is False
    assert body["version"]["version"] == "1.0.0"

    versions = (await client.get("/v1/packages/acme-crm/versions")).json()
    assert [v["version"] for v in versions] == ["1.0.0"]


async def test_upload_duplicate_version_conflicts(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    manifest = sample_manifest_factory(version="1.0.0")
    assert (
        await client.post("/v1/packages", json=_upload_body(manifest))
    ).status_code == 201
    dup = await client.post("/v1/packages", json=_upload_body(manifest))
    assert dup.status_code == 409


async def test_breaking_change_rejected_without_major_bump(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    v1 = sample_manifest_factory(version="1.0.0")
    assert (await client.post("/v1/packages", json=_upload_body(v1))).status_code == 201

    # Add a new REQUIRED field with no default -> breaking. Bump minor only.
    v1_1 = sample_manifest_factory(
        version="1.1.0",
        fields=(
            ConfigField(name="base_url", type="string", required=True),
            ConfigField(name="region", type="string", required=True),
        ),
    )
    resp = await client.post("/v1/packages", json=_upload_body(v1_1))
    assert resp.status_code == 409
    assert "diff requires" in resp.json()["detail"]


async def test_breaking_change_accepted_with_major_bump(
    client: AsyncClient, sample_manifest_factory: Any
) -> None:
    v1 = sample_manifest_factory(version="1.0.0")
    assert (await client.post("/v1/packages", json=_upload_body(v1))).status_code == 201

    v2 = sample_manifest_factory(
        version="2.0.0",
        fields=(
            ConfigField(name="base_url", type="string", required=True),
            ConfigField(name="region", type="string", required=True),
        ),
    )
    resp = await client.post("/v1/packages", json=_upload_body(v2))
    assert resp.status_code == 201
    assert resp.json()["breaking"] is True


async def test_get_versions_for_missing_package_is_404(client: AsyncClient) -> None:
    assert (await client.get("/v1/packages/ghost/versions")).status_code == 404


# ---------------------------------------------------------------------------
# Secret refs
# ---------------------------------------------------------------------------


async def test_create_secret_ref(client: AsyncClient) -> None:
    assert (
        await client.post("/v1/tenants", json={"id": "acme", "display_name": "ACME"})
    ).status_code == 201

    resp = await client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "salesforce-token",
            "uri": "vault://kv/data/tenants/acme/salesforce#token",
        },
    )
    assert resp.status_code == 201

    # Alias re-use in same tenant conflicts.
    dup = await client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "salesforce-token",
            "uri": "vault://kv/data/tenants/acme/salesforce#other",
        },
    )
    assert dup.status_code == 409


async def test_secret_ref_rejects_non_vault_uri(client: AsyncClient) -> None:
    assert (
        await client.post("/v1/tenants", json={"id": "acme", "display_name": "ACME"})
    ).status_code == 201
    resp = await client.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "sf",
            "uri": "https://example.com/token",  # not vault://
        },
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Policy evaluation
# ---------------------------------------------------------------------------


async def test_policy_evaluate_uses_stub_client(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/policies/evaluate",
        json={"package": "cf.egress", "input": {"host": "api.acme.example"}},
    )
    assert resp.status_code == 200
    assert resp.json() == {"allow": True, "reasons": []}


# ---------------------------------------------------------------------------
# Audit log write-through
# ---------------------------------------------------------------------------


async def test_audit_log_records_mutations(client: AsyncClient, repository: Any) -> None:
    await client.post(
        "/v1/tenants",
        json={"id": "acme", "display_name": "ACME"},
        headers={"X-CF-Principal": "spiffe://gateway/ns/default/sa/test"},
    )
    entries = await repository.list_audit()
    assert len(entries) == 1
    entry = entries[0]
    assert entry.actor == "spiffe://gateway/ns/default/sa/test"
    assert entry.action == "tenant.create"
    assert entry.resource_type == "tenant"
    assert entry.resource_id == "acme"

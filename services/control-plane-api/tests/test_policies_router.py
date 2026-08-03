"""HTTP tests for `/v1/policies/*` \u2014 both the enhanced `evaluate`
endpoint (with `bundle` routing into `cf-policy`) and the bundle CRUD.

Deny-by-default is exercised end-to-end: an unknown bundle name must
resolve to `allow=False`, and a syntactically bad bundle must be
rejected at upsert time (not at evaluate time).
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient


_ALLOW_HOST = """
package cf.egress
default allow = false
allow { input.host == "api.example.com" }
"""

_DENY_TENANT = """
package cf.egress
allow { input.host == "api.example.com" }
deny[m] {
    m := "wrong tenant"
    input.tenant == "banned"
}
"""


# ---------------------------------------------------------------------------
# Backwards compatibility: evaluate without `bundle` still routes to OPA.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_evaluate_without_bundle_falls_back_to_opa(client: AsyncClient) -> None:
    # The default test app uses AllowAllOPAClient, so this must be True.
    resp = await client.post(
        "/v1/policies/evaluate",
        json={"package": "cf.egress", "input": {"host": "x"}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allow"] is True


# ---------------------------------------------------------------------------
# cf-policy path: bundle CRUD + deny-by-default evaluation.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_evaluate_missing_bundle_is_deny_by_default(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/policies/evaluate",
        json={
            "package": "cf.egress",
            "input": {"host": "api.example.com"},
            "bundle": "egress",
            "tenant_id": "acme",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allow"] is False
    assert body["reasons"]


@pytest.mark.asyncio
async def test_upsert_then_evaluate_allow(client: AsyncClient) -> None:
    put = await client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": "acme",
            "package": "cf.egress",
            "description": "acme egress allowlist",
            "source": _ALLOW_HOST,
        },
    )
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["id"] == "acme/egress"
    assert body["tenant_id"] == "acme"

    ev = await client.post(
        "/v1/policies/evaluate",
        json={
            "package": "cf.egress",
            "input": {"host": "api.example.com"},
            "bundle": "egress",
            "tenant_id": "acme",
        },
    )
    assert ev.status_code == 200
    assert ev.json()["allow"] is True


@pytest.mark.asyncio
async def test_upsert_rejects_malformed_source(client: AsyncClient) -> None:
    put = await client.put(
        "/v1/policies/bundles/broken",
        json={
            "package": "cf.egress",
            "source": "package cf.egress\nallow { input.host === \"x\" }",
        },
    )
    assert put.status_code == 400
    assert "invalid policy bundle" in put.text


@pytest.mark.asyncio
async def test_upsert_rejects_package_mismatch(client: AsyncClient) -> None:
    put = await client.put(
        "/v1/policies/bundles/mismatch",
        json={
            "package": "cf.egress",
            "source": "package cf.ingress\nallow { true }",
        },
    )
    assert put.status_code == 400


@pytest.mark.asyncio
async def test_deny_rule_wins_over_allow(client: AsyncClient) -> None:
    await client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": None,
            "package": "cf.egress",
            "source": _DENY_TENANT,
        },
    )
    ev = await client.post(
        "/v1/policies/evaluate",
        json={
            "package": "cf.egress",
            "input": {"host": "api.example.com", "tenant": "banned"},
            "bundle": "egress",
        },
    )
    assert ev.status_code == 200
    body = ev.json()
    assert body["allow"] is False
    assert "wrong tenant" in body["reasons"]


@pytest.mark.asyncio
async def test_tenant_bundle_shadows_global(client: AsyncClient) -> None:
    # Global bundle allows public host.
    await client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": None,
            "package": "cf.egress",
            "source": (
                "package cf.egress\n"
                'allow { input.host == "public.example.com" }\n'
            ),
        },
    )
    # Tenant bundle only allows internal host.
    await client.put(
        "/v1/policies/bundles/egress",
        json={
            "tenant_id": "acme",
            "package": "cf.egress",
            "source": (
                "package cf.egress\n"
                'allow { input.host == "internal.acme.corp" }\n'
            ),
        },
    )

    # acme tenant: public host must be denied (tenant bundle shadows global).
    r1 = await client.post(
        "/v1/policies/evaluate",
        json={
            "package": "cf.egress",
            "input": {"host": "public.example.com"},
            "bundle": "egress",
            "tenant_id": "acme",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["allow"] is False

    # Same request with no tenant hits the global bundle -> allowed.
    r2 = await client.post(
        "/v1/policies/evaluate",
        json={
            "package": "cf.egress",
            "input": {"host": "public.example.com"},
            "bundle": "egress",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["allow"] is True


@pytest.mark.asyncio
async def test_get_and_list_and_delete_bundle(client: AsyncClient) -> None:
    await client.put(
        "/v1/policies/bundles/egress",
        json={"tenant_id": "acme", "package": "cf.egress", "source": _ALLOW_HOST},
    )
    await client.put(
        "/v1/policies/bundles/egress",
        json={"tenant_id": None, "package": "cf.egress", "source": _ALLOW_HOST},
    )

    got = await client.get("/v1/policies/bundles/egress", params={"tenant_id": "acme"})
    assert got.status_code == 200
    assert got.json()["id"] == "acme/egress"

    listed = await client.get("/v1/policies/bundles", params={"tenant_id": "acme"})
    assert listed.status_code == 200
    ids = {b["id"] for b in listed.json()}
    assert ids == {"_global/egress", "acme/egress"}

    listed_no_global = await client.get(
        "/v1/policies/bundles",
        params={"tenant_id": "acme", "include_global": "false"},
    )
    assert {b["id"] for b in listed_no_global.json()} == {"acme/egress"}

    deleted = await client.delete(
        "/v1/policies/bundles/egress", params={"tenant_id": "acme"}
    )
    assert deleted.status_code == 204

    # Delete again -> 404.
    missing = await client.delete(
        "/v1/policies/bundles/egress", params={"tenant_id": "acme"}
    )
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_get_missing_bundle_is_404(client: AsyncClient) -> None:
    resp = await client.get("/v1/policies/bundles/nonesuch")
    assert resp.status_code == 404

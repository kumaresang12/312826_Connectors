"""Phase 2 authorization tests (tenant scoping + RBAC).

Everything runs in ``keycloak`` mode with a fake token->principal map so
enforcement actually bites (dev mode is permissive by design). We use
secret-refs as the sample tenant-scoped resource because they only
require a tenant to exist (no package upload), keeping the tests focused
on the authz behaviour.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping

import pytest
import pytest_asyncio
from cf_auth import InvalidTokenError, VerifiedPrincipal
from control_plane_api.app import create_app
from control_plane_api.authz import PLATFORM_ADMIN_SCOPE
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.records import PipelineRecord
from control_plane_api.repository import InMemoryRepository
from control_plane_api.settings import get_settings
from httpx import ASGITransport, AsyncClient

# token -> principal
_PRINCIPALS: dict[str, VerifiedPrincipal] = {
    "t-admin": VerifiedPrincipal(
        tenant="platform",
        subject="admin",
        scopes=frozenset({PLATFORM_ADMIN_SCOPE}),
        audience=("cf-control",),
        issuer="https://kc.test/realms/platform",
    ),
    "t-acme": VerifiedPrincipal(
        tenant="acme",
        subject="user-acme",
        scopes=frozenset(),
        audience=("cf-control",),
        issuer="https://kc.test/realms/acme",
    ),
    "t-acme-writer": VerifiedPrincipal(
        tenant="acme",
        subject="user-writer",
        scopes=frozenset(),
        audience=("cf-control",),
        issuer="https://kc.test/realms/acme",
    ),
    "t-globex": VerifiedPrincipal(
        tenant="globex",
        subject="user-globex",
        scopes=frozenset(),
        audience=("cf-control",),
        issuer="https://kc.test/realms/globex",
    ),
}


class _MapVerifier:
    async def verify(
        self, bearer_token: str, *, hints: Mapping[str, str] | None = None
    ) -> VerifiedPrincipal:
        del hints
        principal = _PRINCIPALS.get(bearer_token)
        if principal is None:
            raise InvalidTokenError("unknown token")
        return principal


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def kc(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    monkeypatch.setenv("CF_CONTROL_AUTH_MODE", "keycloak")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_ISSUER", "https://kc.test/realms/x")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_AUDIENCE", "cf-control")
    get_settings.cache_clear()
    try:
        app = create_app(
            repository=InMemoryRepository(),
            opa_client=AllowAllOPAClient(),
            token_verifier=_MapVerifier(),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        get_settings.cache_clear()


async def _bootstrap_two_tenants(client: AsyncClient) -> None:
    """As platform admin: create acme + globex and one secret ref each."""

    for tid in ("acme", "globex"):
        r = await client.post(
            "/v1/tenants",
            json={"id": tid, "display_name": tid.title()},
            headers=_auth("t-admin"),
        )
        assert r.status_code == 201, r.text
        r = await client.post(
            "/v1/secrets/refs",
            json={
                "tenant_id": tid,
                "alias": f"{tid}-secret",
                "uri": f"vault://secret/data/{tid}",
            },
            headers=_auth("t-admin"),
        )
        assert r.status_code == 201, r.text


# ----------------------------------------------------------------------
# Tenant scoping
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_non_admin_list_is_scoped_to_own_tenant(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    resp = await kc.get("/v1/secrets/refs", headers=_auth("t-acme"))
    assert resp.status_code == 200
    tenants = {row["tenant_id"] for row in resp.json()}
    assert tenants == {"acme"}


@pytest.mark.asyncio
async def test_non_admin_cross_tenant_override_is_403(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    resp = await kc.get(
        "/v1/secrets/refs", params={"tenant_id": "globex"}, headers=_auth("t-acme")
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_non_admin_same_tenant_override_ok(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    resp = await kc.get(
        "/v1/secrets/refs", params={"tenant_id": "acme"}, headers=_auth("t-acme")
    )
    assert resp.status_code == 200
    assert {row["tenant_id"] for row in resp.json()} == {"acme"}


@pytest.mark.asyncio
async def test_admin_sees_all_and_can_target_a_tenant(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    all_resp = await kc.get("/v1/secrets/refs", headers=_auth("t-admin"))
    assert all_resp.status_code == 200
    assert {row["tenant_id"] for row in all_resp.json()} == {"acme", "globex"}

    one = await kc.get(
        "/v1/secrets/refs", params={"tenant_id": "globex"}, headers=_auth("t-admin")
    )
    assert one.status_code == 200
    assert {row["tenant_id"] for row in one.json()} == {"globex"}


# ----------------------------------------------------------------------
# RBAC allow / deny + create-tenant-mismatch
# ----------------------------------------------------------------------


async def _grant(
    client: AsyncClient,
    *,
    principal: str,
    permissions: list[str],
    tenant: str = "acme",
) -> None:
    """As admin: create a role with ``permissions`` and bind ``principal``.

    ``tenant`` must be the principal's *own* tenant for the grant to bite:
    ``require_permission`` reads bindings scoped to ``principal.tenant``.
    """

    role_id = f"role-{principal}"
    r = await client.post(
        "/v1/rbac/roles",
        json={"id": role_id, "description": "test", "permissions": permissions},
        headers=_auth("t-admin"),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/v1/rbac/bindings",
        json={"tenant_id": tenant, "principal": principal, "role_id": role_id},
        headers=_auth("t-admin"),
    )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_rbac_allows_bound_writer(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    await _grant(kc, principal="user-writer", permissions=["secrets:write"])

    resp = await kc.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "acme-writer-secret",
            "uri": "vault://secret/data/acme2",
        },
        headers=_auth("t-acme-writer"),
    )
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_rbac_denies_unbound_user(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    # user-acme has no bindings at all.
    resp = await kc.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "acme-nope",
            "uri": "vault://secret/data/nope",
        },
        headers=_auth("t-acme"),
    )
    assert resp.status_code == 403
    assert "permission" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_rbac_wildcard_permission_allows(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    await _grant(kc, principal="user-writer", permissions=["secrets:*"])
    resp = await kc.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "acme",
            "alias": "acme-wild",
            "uri": "vault://secret/data/wild",
        },
        headers=_auth("t-acme-writer"),
    )
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_create_into_other_tenant_is_403(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    await _grant(kc, principal="user-writer", permissions=["secrets:write"])
    # Has the permission in its own tenant, but targets globex.
    resp = await kc.post(
        "/v1/secrets/refs",
        json={
            "tenant_id": "globex",
            "alias": "cross-tenant",
            "uri": "vault://secret/data/x",
        },
        headers=_auth("t-acme-writer"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_non_admin_cannot_create_tenant(kc: AsyncClient) -> None:
    resp = await kc.post(
        "/v1/tenants",
        json={"id": "rogue", "display_name": "Rogue"},
        headers=_auth("t-acme"),
    )
    assert resp.status_code == 403


# ----------------------------------------------------------------------
# Pipeline plane — item routes are tenant-scoped by id (P6).
#
# The collection list has always been scoped, but a pipeline id travels in
# console URLs, and an id alone must not be enough to read, run, or delete
# another tenant's pipeline. Reads answer 404 rather than 403 so the reply
# does not confirm that the id exists.
# ----------------------------------------------------------------------


async def _seed_acme_pipeline(client: AsyncClient) -> str:
    """Insert a pipeline owned by ``acme`` straight into the repository.

    Bypasses ``POST /v1/pipelines`` deliberately: creating one needs a
    published package and a connector instance, none of which this test is
    about.
    """

    repo = client._transport.app.state.repository  # type: ignore[attr-defined]
    record = PipelineRecord(
        tenant_id="acme",
        name="acme-secret-flow",
        display_name="ACME secret flow",
        trigger={"type": "manual"},
        source={"connection_id": "conn-acme", "capability": "list_contacts"},
        sinks=[{"sink_type": "cognee", "config": {"corpus": "acme/crm"}}],
    )
    created = await repo.create_pipeline(record)
    return str(created.id)


@pytest.mark.asyncio
async def test_pipeline_item_routes_are_scoped_by_tenant(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    pid = await _seed_acme_pipeline(kc)

    own = await kc.get(f"/v1/pipelines/{pid}", headers=_auth("t-acme"))
    assert own.status_code == 200, own.text
    assert own.json()["tenant_id"] == "acme"

    for path in (f"/v1/pipelines/{pid}", f"/v1/pipelines/{pid}/runs"):
        stranger = await kc.get(path, headers=_auth("t-globex"))
        assert stranger.status_code == 404, f"{path}: {stranger.text}"

    admin = await kc.get(f"/v1/pipelines/{pid}", headers=_auth("t-admin"))
    assert admin.status_code == 200, admin.text


@pytest.mark.asyncio
async def test_pipeline_delete_across_tenants_is_404(kc: AsyncClient) -> None:
    await _bootstrap_two_tenants(kc)
    pid = await _seed_acme_pipeline(kc)
    # Bound in globex — the caller genuinely holds the permission, so a 404
    # here proves the tenant check bit rather than the RBAC gate.
    await _grant(
        kc,
        principal="user-globex",
        permissions=["connectors:write"],
        tenant="globex",
    )

    resp = await kc.delete(f"/v1/pipelines/{pid}", headers=_auth("t-globex"))
    assert resp.status_code == 404, resp.text

    # And the pipeline is still there for its owner.
    still = await kc.get(f"/v1/pipelines/{pid}", headers=_auth("t-acme"))
    assert still.status_code == 200

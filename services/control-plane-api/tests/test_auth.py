"""Phase 1 auth middleware tests.

Covers the two modes wired in ``control_plane_api.auth``:

- ``dev`` (default): permissive — header-less callers keep working, and
  the audit actor comes from ``X-CF-Principal`` when present.
- ``keycloak``: a valid bearer is mandatory; the token's tenant is
  authoritative and any tenant header must match it. A fake verifier
  stands in for a real Keycloak so the test stays hermetic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping

import pytest
import pytest_asyncio
from cf_auth import InvalidTokenError, VerifiedPrincipal
from control_plane_api.app import create_app
from control_plane_api.auth import AuthFailure, resolve_principal
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.repository import InMemoryRepository
from control_plane_api.settings import Settings, get_settings
from httpx import ASGITransport, AsyncClient


class _FakeVerifier:
    """Accepts only the token ``"good"``; returns a fixed principal."""

    def __init__(self, principal: VerifiedPrincipal) -> None:
        self._principal = principal

    async def verify(
        self, bearer_token: str, *, hints: Mapping[str, str] | None = None
    ) -> VerifiedPrincipal:
        del hints
        if bearer_token != "good":
            raise InvalidTokenError("bad token")
        return self._principal


def _principal(tenant: str = "acme", subject: str = "user-1") -> VerifiedPrincipal:
    return VerifiedPrincipal(
        tenant=tenant,
        subject=subject,
        scopes=frozenset(),
        audience=("cf-control",),
        issuer="https://kc.test/realms/acme",
    )


@pytest_asyncio.fixture
async def keycloak_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    """A control-plane client running in ``keycloak`` mode with a fake verifier."""

    monkeypatch.setenv("CF_CONTROL_AUTH_MODE", "keycloak")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_ISSUER", "https://kc.test/realms/acme")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_AUDIENCE", "cf-control")
    get_settings.cache_clear()
    try:
        app = create_app(
            repository=InMemoryRepository(),
            opa_client=AllowAllOPAClient(),
            token_verifier=_FakeVerifier(_principal()),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        get_settings.cache_clear()


# ----------------------------------------------------------------------
# Dev mode (default) — permissive, preserves today's behaviour
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dev_mode_allows_requests_without_a_token(client: AsyncClient) -> None:
    resp = await client.get("/v1/tenants")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_dev_mode_actor_comes_from_principal_header(client: AsyncClient) -> None:
    # Create a tenant as "alice"; the audit actor should be "alice".
    await client.post(
        "/v1/tenants",
        json={"id": "t-audit", "display_name": "Audit T"},
        headers={"X-CF-Principal": "alice"},
    )
    resp = await client.get("/v1/audit", params={"action": "tenant.create"})
    assert resp.status_code == 200
    entries = resp.json()["items"]
    creates = [e for e in entries if e.get("resource_id") == "t-audit"]
    assert creates, "expected a tenant.create audit entry"
    assert creates[0]["actor"] == "alice"


# ----------------------------------------------------------------------
# Keycloak mode — bearer required, token tenant is authoritative
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_keycloak_public_path_bypasses_auth(
    keycloak_client: AsyncClient,
) -> None:
    resp = await keycloak_client.get("/v1/system/version")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_keycloak_missing_bearer_is_401(keycloak_client: AsyncClient) -> None:
    resp = await keycloak_client.get("/v1/tenants")
    assert resp.status_code == 401
    assert resp.json()["code"] == "missing_bearer"


@pytest.mark.asyncio
async def test_keycloak_invalid_token_is_401(keycloak_client: AsyncClient) -> None:
    resp = await keycloak_client.get(
        "/v1/tenants", headers={"Authorization": "Bearer nope"}
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "invalid_token"


@pytest.mark.asyncio
async def test_keycloak_valid_token_is_accepted(keycloak_client: AsyncClient) -> None:
    resp = await keycloak_client.get(
        "/v1/tenants", headers={"Authorization": "Bearer good"}
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_keycloak_tenant_header_mismatch_is_403(
    keycloak_client: AsyncClient,
) -> None:
    resp = await keycloak_client.get(
        "/v1/tenants",
        headers={"Authorization": "Bearer good", "X-Tenant-Id": "other"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "tenant_mismatch"


# ----------------------------------------------------------------------
# resolve_principal unit coverage
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_principal_dev_falls_back_to_anonymous() -> None:
    settings = Settings(auth_mode="dev")
    from cf_auth import AllowAllVerifier

    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=settings,
        authorization_header=None,
        tenant_header=None,
        principal_hint=None,
    )
    assert isinstance(result, VerifiedPrincipal)
    assert result.subject == "anonymous"
    assert result.tenant == "dev"


@pytest.mark.asyncio
async def test_resolve_principal_keycloak_missing_bearer_returns_failure() -> None:
    settings = Settings(
        auth_mode="keycloak",
        keycloak_issuer="https://kc.test/realms/acme",
        keycloak_audience="cf-control",
    )
    result = await resolve_principal(
        verifier=_FakeVerifier(_principal()),
        settings=settings,
        authorization_header=None,
        tenant_header=None,
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 401
    assert result.reason == "missing_bearer"

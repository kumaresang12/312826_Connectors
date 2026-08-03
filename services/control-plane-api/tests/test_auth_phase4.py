"""Phase 4 auth tests: PAT verification + the OIDC token-exchange broker.

Two surfaces are covered here:

- **PAT verification** (``control_plane_api.auth``): a ``cfp_`` bearer is
  resolved against the PAT store into a :class:`cf_auth.VerifiedPrincipal`
  in both dev and keycloak modes; unknown / revoked / expired tokens and
  tenant mismatches are rejected.
- **/v1/auth/token broker** (``routers.auth``): the control plane
  completes the authorization-code exchange with Keycloak server-side. A
  mock-transport ``httpx`` client stands in for the IdP so the test stays
  hermetic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from cf_auth import AllowAllVerifier, InvalidTokenError, VerifiedPrincipal
from control_plane_api.app import create_app
from control_plane_api.auth import AuthFailure, _hash_pat, resolve_principal
from control_plane_api.opa import AllowAllOPAClient
from control_plane_api.records import PATRecord, TenantRecord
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


_PLAINTEXT = "cfp_secret-token-value"


def _pat_record(
    *,
    tenant: str = "acme",
    subject: str = "ci-bot",
    scopes: list[str] | None = None,
    revoked: bool = False,
    expires_in: int | None = None,
) -> PATRecord:
    now = datetime.now(UTC)
    return PATRecord(
        tenant_id=tenant,
        subject=subject,
        name="ci",
        token_hash=_hash_pat(_PLAINTEXT),
        scopes=scopes or [],
        created_at=now,
        expires_at=(now + timedelta(seconds=expires_in)) if expires_in is not None else None,
        revoked_at=now if revoked else None,
    )


def _lookup(record: PATRecord | None):
    async def _fn(token_hash: str) -> PATRecord | None:
        del token_hash
        return record

    return _fn


_DEV = Settings(auth_mode="dev")


# ----------------------------------------------------------------------
# PAT verification — resolve_principal unit coverage
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pat_valid_resolves_to_principal_with_scopes() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header=None,
        pat_lookup=_lookup(_pat_record(scopes=["connectors:read", "runs:read"])),
    )
    assert isinstance(result, VerifiedPrincipal)
    assert result.tenant == "acme"
    assert result.subject == "ci-bot"
    assert result.issuer == "cf-pat"
    assert result.scopes == frozenset({"connectors:read", "runs:read"})


@pytest.mark.asyncio
async def test_pat_unknown_is_401() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header=None,
        pat_lookup=_lookup(None),
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 401
    assert result.reason == "invalid_pat"


@pytest.mark.asyncio
async def test_pat_revoked_is_401() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header=None,
        pat_lookup=_lookup(_pat_record(revoked=True)),
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 401
    assert result.reason == "pat_revoked"


@pytest.mark.asyncio
async def test_pat_expired_is_401() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header=None,
        pat_lookup=_lookup(_pat_record(expires_in=-10)),
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 401
    assert result.reason == "pat_expired"


@pytest.mark.asyncio
async def test_pat_tenant_header_mismatch_is_403() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header="other",
        pat_lookup=_lookup(_pat_record()),
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 403
    assert result.reason == "tenant_mismatch"


@pytest.mark.asyncio
async def test_pat_without_lookup_is_unsupported() -> None:
    result = await resolve_principal(
        verifier=AllowAllVerifier(),
        settings=_DEV,
        authorization_header=f"Bearer {_PLAINTEXT}",
        tenant_header=None,
        pat_lookup=None,
    )
    assert isinstance(result, AuthFailure)
    assert result.status == 401
    assert result.reason == "pat_unsupported"


# ----------------------------------------------------------------------
# PAT verification — end-to-end through the middleware (keycloak mode)
# ----------------------------------------------------------------------


@pytest_asyncio.fixture
async def keycloak_pat_client(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    """Keycloak-mode client whose repo holds a seeded, active PAT."""

    monkeypatch.setenv("CF_CONTROL_AUTH_MODE", "keycloak")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_ISSUER", "https://kc.test/realms/acme")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_AUDIENCE", "cf-control")
    get_settings.cache_clear()
    try:
        repo = InMemoryRepository()
        await repo.create_tenant(TenantRecord(id="acme", display_name="Acme"))
        await repo.create_pat(_pat_record(scopes=["connectors:read"]))
        app = create_app(
            repository=repo,
            opa_client=AllowAllOPAClient(),
            token_verifier=_FakeVerifier(_principal()),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_keycloak_pat_is_accepted_end_to_end(
    keycloak_pat_client: AsyncClient,
) -> None:
    # No JWT, only a PAT — the middleware must accept it and scope the
    # list to the PAT's tenant.
    resp = await keycloak_pat_client.get(
        "/v1/connectors", headers={"Authorization": f"Bearer {_PLAINTEXT}"}
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_keycloak_unknown_pat_is_401(
    keycloak_pat_client: AsyncClient,
) -> None:
    resp = await keycloak_pat_client.get(
        "/v1/connectors", headers={"Authorization": "Bearer cfp_not-a-real-token"}
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "invalid_pat"


# ----------------------------------------------------------------------
# /v1/auth/token broker
# ----------------------------------------------------------------------


def _make_keycloak_app(
    monkeypatch: pytest.MonkeyPatch,
    handler,
):
    """Build a keycloak-mode app with a mock-transport OIDC http client."""

    monkeypatch.setenv("CF_CONTROL_AUTH_MODE", "keycloak")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_ISSUER", "https://kc.test/realms/acme")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_AUDIENCE", "cf-control")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_CLIENT_ID", "cf-console")
    monkeypatch.setenv("CF_CONTROL_KEYCLOAK_CLIENT_SECRET", "s3cr3t")
    get_settings.cache_clear()
    app = create_app(
        repository=InMemoryRepository(),
        opa_client=AllowAllOPAClient(),
        token_verifier=_FakeVerifier(_principal()),
    )
    app.state.oidc_http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )
    return app


@pytest.mark.asyncio
async def test_token_exchange_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode()
        return httpx.Response(
            200,
            json={
                "access_token": "at-xyz",
                "token_type": "Bearer",
                "expires_in": 300,
                "refresh_token": "rt-should-not-be-forwarded",
                "scope": "openid profile",
            },
        )

    app = _make_keycloak_app(monkeypatch, handler)
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            resp = await ac.post(
                "/v1/auth/token",
                json={
                    "grant_type": "authorization_code",
                    "code": "abc",
                    "redirect_uri": "http://localhost:8091/auth/callback",
                    "code_verifier": "ver-123",
                },
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["access_token"] == "at-xyz"
        assert data["expires_in"] == 300
        # The refresh token must never be forwarded to the browser.
        assert "refresh_token" not in data
        # The exchange hit Keycloak's token endpoint with the confidential
        # secret + PKCE verifier + code.
        assert captured["url"].endswith("/protocol/openid-connect/token")
        assert "code=abc" in captured["body"]
        assert "client_secret=s3cr3t" in captured["body"]
        assert "code_verifier=ver-123" in captured["body"]
    finally:
        await app.state.oidc_http_client.aclose()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_token_exchange_idp_rejection_is_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": "invalid_grant", "error_description": "Code not valid"},
        )

    app = _make_keycloak_app(monkeypatch, handler)
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            resp = await ac.post(
                "/v1/auth/token",
                json={
                    "grant_type": "authorization_code",
                    "code": "stale",
                    "redirect_uri": "http://localhost:8091/auth/callback",
                },
            )
        assert resp.status_code == 401
        assert resp.json()["detail"] == "Code not valid"
    finally:
        await app.state.oidc_http_client.aclose()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_token_exchange_requires_keycloak_mode(client: AsyncClient) -> None:
    # Default fixture runs in dev mode; the broker is a no-op there.
    resp = await client.post(
        "/v1/auth/token",
        json={
            "grant_type": "authorization_code",
            "code": "abc",
            "redirect_uri": "http://localhost/auth/callback",
        },
    )
    assert resp.status_code == 501

"""Tests for cf-auth (Phase 8).

Covers:

- Error taxonomy: every failure mode is a subclass of
  ``TokenVerificationError`` with a distinct ``reason_code``.
- ``AllowAllVerifier``: rejects empty tokens, honours ``hints["tenant"]``
  and ``hints["scopes"]``, never leaks the raw token into ``claims``.
- ``VerifiedPrincipal``: frozen, ``extra=forbid``, ``has_scope`` works.
- ``KeycloakOIDCVerifier``: JWKS fetch is cached; a valid RS256 JWT
  produces the expected principal; expired / wrong-audience / wrong-
  issuer / missing-tenant-claim tokens raise the matching subclass.
  Tests skip cleanly when ``python-jose`` isn't installed so the
  default ``uv sync --extra dev`` stays green.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest
from cf_auth import (
    AllowAllVerifier,
    AudienceMismatchError,
    ExpiredTokenError,
    InvalidTokenError,
    IssuerMismatchError,
    KeycloakOIDCVerifier,
    KeycloakRealmConfig,
    TokenVerificationError,
    TokenVerifier,
    VerifiedPrincipal,
)

# The Keycloak verifier needs python-jose + cryptography. When either is
# missing, everything below the divider is skipped so the default dev
# sync (no [oidc] extra) still runs the core suite.
_HAS_OIDC_EXTRAS = True
try:
    import cryptography as _cryptography  # noqa: F401
    from jose import jwt as _jose_jwt  # noqa: F401
except ImportError:  # pragma: no cover - depends on install extras
    _HAS_OIDC_EXTRAS = False

requires_oidc = pytest.mark.skipif(
    not _HAS_OIDC_EXTRAS,
    reason="python-jose[cryptography] extra not installed",
)


# ---------------------------------------------------------------------------
# Error taxonomy
# ---------------------------------------------------------------------------


def test_every_error_is_token_verification_error() -> None:
    for cls in (
        InvalidTokenError,
        ExpiredTokenError,
        AudienceMismatchError,
        IssuerMismatchError,
    ):
        assert issubclass(cls, TokenVerificationError)


def test_reason_codes_are_distinct() -> None:
    codes = {
        InvalidTokenError.reason_code,
        ExpiredTokenError.reason_code,
        AudienceMismatchError.reason_code,
        IssuerMismatchError.reason_code,
    }
    assert len(codes) == 4


# ---------------------------------------------------------------------------
# VerifiedPrincipal
# ---------------------------------------------------------------------------


def test_verified_principal_is_frozen_and_strict() -> None:
    p = VerifiedPrincipal(
        tenant="acme",
        subject="user-1",
        scopes=frozenset({"mcp:call:x__y"}),
        audience=("cf-mcp",),
        issuer="https://kc/realms/acme",
    )
    with pytest.raises(Exception):  # noqa: PT011 - pydantic FrozenInstanceError variant
        p.tenant = "beta"  # type: ignore[misc]
    assert p.has_scope("mcp:call:x__y")
    assert not p.has_scope("mcp:call:x__z")


def test_verified_principal_forbids_extra_fields() -> None:
    with pytest.raises(Exception):  # noqa: PT011
        VerifiedPrincipal(
            tenant="acme",
            subject="user-1",
            scopes=frozenset(),
            audience=("cf-mcp",),
            issuer="i",
            surprise="nope",  # type: ignore[call-arg]
        )


# ---------------------------------------------------------------------------
# AllowAllVerifier
# ---------------------------------------------------------------------------


async def test_allow_all_verifier_uses_hints() -> None:
    v = AllowAllVerifier()
    p = await v.verify(
        "any-token", hints={"tenant": "acme", "scopes": "mcp:call:x__y mcp:call:x__z"}
    )
    assert p.tenant == "acme"
    assert p.scopes == frozenset({"mcp:call:x__y", "mcp:call:x__z"})
    # The raw token never leaks into claims.
    assert "_raw_token_len" in p.claims
    assert "any-token" not in str(p.claims)


async def test_allow_all_verifier_rejects_empty_token() -> None:
    v = AllowAllVerifier()
    with pytest.raises(InvalidTokenError):
        await v.verify("")


async def test_allow_all_verifier_is_a_token_verifier() -> None:
    assert isinstance(AllowAllVerifier(), TokenVerifier)


# ---------------------------------------------------------------------------
# KeycloakOIDCVerifier — needs the [oidc] extras.
# ---------------------------------------------------------------------------


ISSUER = "https://kc.example/realms/acme"
AUDIENCE = "cf-mcp"


def _base_claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "iat": now,
        "exp": now + 300,
        "scope": "mcp:call:salesforce-orders__list_orders",
        "cf_tenant": "acme",
    }
    claims.update(overrides)
    return claims


def _mock_jwks_transport(jwks: dict[str, Any]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/certs")
        return httpx.Response(200, json=jwks)

    return httpx.MockTransport(handler)


@pytest.fixture(scope="module")
def rsa_key_pair() -> dict[str, Any]:
    """Generate an RSA key + JWK pair for signing test tokens."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwk

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    public_jwk = jwk.construct(public_pem, algorithm="RS256").to_dict()
    public_jwk["kid"] = "test-key"
    public_jwk["alg"] = "RS256"
    public_jwk["use"] = "sig"
    return {"private_pem": private_pem, "public_jwk": public_jwk}


def _sign(claims: dict[str, Any], keys: dict[str, Any]) -> str:
    from jose import jwt as jose_jwt

    return jose_jwt.encode(
        claims,
        keys["private_pem"],
        algorithm="RS256",
        headers={"kid": "test-key"},
    )


@requires_oidc
async def test_keycloak_verifier_happy_path(rsa_key_pair: dict[str, Any]) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    http = httpx.AsyncClient(transport=_mock_jwks_transport(jwks))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE),
        http_client=http,
    )
    token = _sign(_base_claims(), rsa_key_pair)
    principal = await v.verify(token)
    assert principal.tenant == "acme"
    assert principal.subject == "user-1"
    assert "mcp:call:salesforce-orders__list_orders" in principal.scopes
    assert AUDIENCE in principal.audience
    assert principal.issuer == ISSUER
    await http.aclose()


@requires_oidc
async def test_keycloak_verifier_caches_jwks(rsa_key_pair: dict[str, Any]) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    fetches = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        return httpx.Response(200, json=jwks)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE),
        http_client=http,
        jwks_cache_seconds=600,
    )
    token = _sign(_base_claims(), rsa_key_pair)
    await v.verify(token)
    await v.verify(token)
    await v.verify(token)
    assert fetches == 1
    await http.aclose()


@requires_oidc
async def test_keycloak_verifier_rejects_expired_token(
    rsa_key_pair: dict[str, Any],
) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    http = httpx.AsyncClient(transport=_mock_jwks_transport(jwks))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE, leeway_seconds=0),
        http_client=http,
    )
    now = int(time.time())
    token = _sign(_base_claims(iat=now - 3600, exp=now - 60), rsa_key_pair)
    with pytest.raises(ExpiredTokenError):
        await v.verify(token)
    await http.aclose()


@requires_oidc
async def test_keycloak_verifier_rejects_wrong_audience(
    rsa_key_pair: dict[str, Any],
) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    http = httpx.AsyncClient(transport=_mock_jwks_transport(jwks))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE),
        http_client=http,
    )
    token = _sign(_base_claims(aud="someone-else"), rsa_key_pair)
    with pytest.raises(AudienceMismatchError):
        await v.verify(token)
    await http.aclose()


@requires_oidc
async def test_keycloak_verifier_rejects_wrong_issuer(
    rsa_key_pair: dict[str, Any],
) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    http = httpx.AsyncClient(transport=_mock_jwks_transport(jwks))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE),
        http_client=http,
    )
    token = _sign(_base_claims(iss="https://evil/realms/acme"), rsa_key_pair)
    with pytest.raises(IssuerMismatchError):
        await v.verify(token)
    await http.aclose()


@requires_oidc
async def test_keycloak_verifier_requires_tenant_claim(
    rsa_key_pair: dict[str, Any],
) -> None:
    jwks = {"keys": [rsa_key_pair["public_jwk"]]}
    http = httpx.AsyncClient(transport=_mock_jwks_transport(jwks))
    v = KeycloakOIDCVerifier(
        KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE),
        http_client=http,
    )
    claims = _base_claims()
    claims.pop("cf_tenant")
    token = _sign(claims, rsa_key_pair)
    with pytest.raises(InvalidTokenError, match="tenant"):
        await v.verify(token)
    await http.aclose()


async def test_keycloak_verifier_rejects_empty_token() -> None:
    # This case never touches jose (empty-token short-circuit runs first),
    # so it exercises the class regardless of extras.
    v = KeycloakOIDCVerifier(KeycloakRealmConfig(issuer=ISSUER, audience=AUDIENCE))
    with pytest.raises(InvalidTokenError):
        await v.verify("")
    await v.aclose()

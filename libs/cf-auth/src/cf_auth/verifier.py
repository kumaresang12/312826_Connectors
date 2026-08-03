"""Token verifiers.

Two shipping today:

- :class:`AllowAllVerifier` — dev/tests. Reads the tenant from a header
  or a pre-parsed hint and returns a :class:`VerifiedPrincipal`. Never
  enable in production; the MCP settings gate this behind an explicit
  ``auth_mode=\"dev\"``.
- :class:`KeycloakOIDCVerifier` — production. Validates a bearer JWT
  against a Keycloak realm's JWKS, pins issuer + audience, extracts
  tenant + scopes.

Design notes:

- Verification is async so a JWKS refresh can hit the network without
  blocking the event loop.
- The verifier never returns the raw token. Callers that need to audit
  it should log ``VerifiedPrincipal.claims`` selectively.
- ``python-jose`` is imported lazily so the ``[oidc]`` extra is truly
  optional; the ``AllowAllVerifier`` never triggers the import.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

from cf_auth.errors import (
    AudienceMismatchError,
    ExpiredTokenError,
    InvalidTokenError,
    IssuerMismatchError,
)
from cf_auth.principal import VerifiedPrincipal


@runtime_checkable
class TokenVerifier(Protocol):
    """Verify a bearer token and return a :class:`VerifiedPrincipal`.

    Implementations raise :class:`~cf_auth.errors.TokenVerificationError`
    (or a subclass) on any failure. They MUST NOT return ``None`` — a
    failed verification is always an exception so the caller cannot
    accidentally treat "no principal" as success.

    ``hints`` carries per-request context the verifier may need but
    that isn't in the token itself — most commonly the request's
    tenant header, used only by the dev verifier.
    """

    async def verify(
        self, bearer_token: str, *, hints: Mapping[str, str] | None = None
    ) -> VerifiedPrincipal: ...


# ---------------------------------------------------------------------------
# Dev verifier
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AllowAllVerifier:
    """Trusts anything. Reads tenant from ``hints["tenant"]``.

    Behaviour:

    - Any non-empty ``bearer_token`` is accepted; the token itself is
      recorded in the principal's ``claims`` under ``"_raw_token_len"``
      as a length only (never the bytes).
    - The tenant comes from ``hints["tenant"]``; missing → the
      configured ``default_tenant``.
    - Scopes come from ``hints["scopes"]`` (space-separated) if
      provided; otherwise the configured ``default_scopes``.

    This is what production settings.auth_mode="dev" wires so existing
    tests continue to run without a Keycloak in the loop.
    """

    default_tenant: str = "dev"
    default_scopes: frozenset[str] = field(default_factory=frozenset)
    issuer: str = "cf-dev"
    audience: str = "cf-mcp"

    async def verify(
        self, bearer_token: str, *, hints: Mapping[str, str] | None = None
    ) -> VerifiedPrincipal:
        if not bearer_token:
            raise InvalidTokenError("empty bearer token")
        hints = hints or {}
        tenant = hints.get("tenant") or self.default_tenant
        raw_scopes = hints.get("scopes")
        scopes = (
            frozenset(raw_scopes.split()) if raw_scopes else frozenset(self.default_scopes)
        )
        return VerifiedPrincipal(
            tenant=tenant,
            subject=hints.get("subject", "dev-user"),
            scopes=scopes,
            audience=(self.audience,),
            issuer=self.issuer,
            claims={"_raw_token_len": len(bearer_token), "_verifier": "dev"},
        )


# ---------------------------------------------------------------------------
# Keycloak OIDC verifier
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeycloakRealmConfig:
    """Configuration for one Keycloak realm.

    ``issuer`` is the exact ``iss`` claim value expected on incoming
    tokens (typically ``{server_url}/realms/{realm}``). ``audience`` is
    the client id the MCP server is registered as inside that realm;
    the verifier accepts a token iff its ``aud`` includes this value.

    ``tenant_claim`` names the JWT claim that carries the tenant id.
    Keycloak clients typically add a mapper that writes the tenant to a
    custom claim named ``cf_tenant``.

    ``jwks_uri`` overrides the default ``{issuer}/protocol/openid-connect/certs``;
    unset for stock Keycloak.

    ``leeway_seconds`` tolerates small clock skew when checking ``exp``
    and ``nbf`` — Keycloak's own default is 60 seconds.
    """

    issuer: str
    audience: str
    tenant_claim: str = "cf_tenant"
    jwks_uri: str | None = None
    leeway_seconds: int = 60
    # Algorithms Keycloak may sign with. RS256 is Keycloak's default;
    # the rest are here so an operator can rotate to ES256/RS512 without
    # a code change.
    allowed_algorithms: tuple[str, ...] = ("RS256", "RS512", "ES256")


class KeycloakOIDCVerifier:
    """OAuth 2.1 resource server verifier backed by Keycloak.

    Instances are cheap and safe to share across requests. The JWKS is
    fetched on first use and cached for ``jwks_cache_seconds``; a
    signature-verification failure invalidates the cache so a rotated
    key is picked up on the next call.

    ``python-jose[cryptography]`` is imported lazily; a call to
    :meth:`verify` without the extra installed raises a clear
    :class:`RuntimeError` at first use rather than at import time.
    """

    def __init__(
        self,
        realm: KeycloakRealmConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        jwks_cache_seconds: int = 600,
        now: Any = None,
    ) -> None:
        self._realm = realm
        self._http = http_client
        self._own_http = http_client is None
        self._jwks_cache_seconds = jwks_cache_seconds
        self._jwks: dict[str, Any] | None = None
        self._jwks_fetched_at: float = 0.0
        self._now = now or time.time

    @property
    def realm(self) -> KeycloakRealmConfig:
        return self._realm

    def _jwks_url(self) -> str:
        return (
            self._realm.jwks_uri
            or f"{self._realm.issuer.rstrip('/')}/protocol/openid-connect/certs"
        )

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=5.0)
            self._own_http = True
        return self._http

    async def _load_jwks(self, *, force: bool = False) -> dict[str, Any]:
        now = self._now()
        if (
            not force
            and self._jwks is not None
            and now - self._jwks_fetched_at < self._jwks_cache_seconds
        ):
            return self._jwks
        client = await self._get_http()
        resp = await client.get(self._jwks_url())
        resp.raise_for_status()
        jwks = resp.json()
        if not isinstance(jwks, dict) or "keys" not in jwks:
            raise InvalidTokenError("JWKS response is malformed")
        self._jwks = jwks
        self._jwks_fetched_at = now
        return jwks

    async def aclose(self) -> None:
        if self._own_http and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def verify(
        self, bearer_token: str, *, hints: Mapping[str, str] | None = None
    ) -> VerifiedPrincipal:
        del hints  # verifier trusts the token, not per-request hints
        if not bearer_token:
            raise InvalidTokenError("empty bearer token")
        try:
            from jose import jwt as jose_jwt  # noqa: PLC0415 - lazy
            from jose.exceptions import (  # noqa: PLC0415 - lazy
                ExpiredSignatureError,
                JWTClaimsError,
                JWTError,
            )
        except ImportError as exc:  # pragma: no cover - depends on extras
            raise RuntimeError(
                "KeycloakOIDCVerifier requires the 'oidc' extra "
                "(pip install cf-auth[oidc])"
            ) from exc

        jwks = await self._load_jwks()
        try:
            claims = jose_jwt.decode(
                bearer_token,
                jwks,
                algorithms=list(self._realm.allowed_algorithms),
                audience=self._realm.audience,
                issuer=self._realm.issuer,
                options={"leeway": self._realm.leeway_seconds},
            )
        except ExpiredSignatureError as exc:
            raise ExpiredTokenError(str(exc)) from exc
        except JWTClaimsError as exc:
            msg = str(exc).lower()
            # python-jose raises JWTClaimsError for both audience and
            # issuer mismatches — keep the distinction for audit.
            if "audience" in msg:
                raise AudienceMismatchError(str(exc)) from exc
            if "issuer" in msg:
                raise IssuerMismatchError(str(exc)) from exc
            raise InvalidTokenError(str(exc)) from exc
        except JWTError as exc:
            # First failure could just be a rotated key; refresh once
            # and try again before giving up.
            if self._jwks_fetched_at != 0.0:
                await self._load_jwks(force=True)
                try:
                    claims = jose_jwt.decode(
                        bearer_token,
                        self._jwks,
                        algorithms=list(self._realm.allowed_algorithms),
                        audience=self._realm.audience,
                        issuer=self._realm.issuer,
                        options={"leeway": self._realm.leeway_seconds},
                    )
                except JWTError as exc2:
                    raise InvalidTokenError(str(exc2)) from exc2
            else:
                raise InvalidTokenError(str(exc)) from exc

        tenant = claims.get(self._realm.tenant_claim)
        if not isinstance(tenant, str) or not tenant:
            raise InvalidTokenError(
                f"token is missing tenant claim {self._realm.tenant_claim!r}"
            )
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise InvalidTokenError("token is missing 'sub' claim")
        scope_str = claims.get("scope", "")
        scopes = (
            frozenset(scope_str.split()) if isinstance(scope_str, str) else frozenset()
        )
        aud = claims.get("aud")
        audience: tuple[str, ...]
        if isinstance(aud, list):
            audience = tuple(str(a) for a in aud)
        elif isinstance(aud, str):
            audience = (aud,)
        else:  # pragma: no cover - jose already rejected this
            raise InvalidTokenError("token has no 'aud' claim after verification")

        return VerifiedPrincipal(
            tenant=tenant,
            subject=subject,
            scopes=scopes,
            audience=audience,
            issuer=self._realm.issuer,
            claims=dict(claims),
        )


__all__ = [
    "AllowAllVerifier",
    "KeycloakOIDCVerifier",
    "KeycloakRealmConfig",
    "TokenVerifier",
]

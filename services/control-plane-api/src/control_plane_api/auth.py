"""Phase 1 auth wiring for the control plane.

This module turns an inbound HTTP request into a verified
:class:`cf_auth.VerifiedPrincipal` and installs the middleware that runs
that resolution for every ``/v1/*`` request. It mirrors the
``northbound-mcp`` pattern (``northbound_mcp/auth.py``) so both planes
share one principal model, but adapts two behaviours to the control
plane's REST surface:

- **Dev mode is permissive.** Unlike MCP (which requires a tenant header
  even in dev), the control plane keeps working with *no* headers at all
  so the existing test-suite and the local console — which today send no
  token — are unaffected. The tenant falls back to ``dev`` and the actor
  to ``anonymous``.
- **Failures are HTTP, not JSON-RPC.** The middleware returns an RFC-7807
  ``ProblemDetail`` body with the right status code (401 / 403).

See docs/architecture/auth_pcid_like_flow.md §10 and §12.4.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING

from cf_auth import (
    AllowAllVerifier,
    KeycloakOIDCVerifier,
    KeycloakRealmConfig,
    TokenVerificationError,
    TokenVerifier,
    VerifiedPrincipal,
)
from cf_http import PROBLEM_MEDIA_TYPE, ProblemDetail
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI

    from control_plane_api.records import PATRecord
    from control_plane_api.settings import Settings

    # Async lookup of a PAT by its SHA-256 hex digest (i.e.
    # ``Repository.get_pat_by_hash``). Injected into ``resolve_principal``
    # so the auth layer never imports the repository directly.
    PatLookup = Callable[[str], Awaitable[PATRecord | None]]


# Paths that must never require auth: liveness/readiness, the OpenAPI
# document + docs UIs, and the public version probe the console pings to
# confirm the API is reachable before a session exists.
_PUBLIC_PATHS: frozenset[str] = frozenset(
    {
        "/",
        "/healthz",
        "/readyz",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/v1/system/version",
        # Phase 4: the OIDC token-exchange broker runs before a session
        # exists, so it can't require a token itself.
        "/v1/auth/token",
    }
)

# Prefixes bypassed wholesale (sub-app mounts / docs assets).
_PUBLIC_PREFIXES: tuple[str, ...] = ("/metrics", "/docs")


def _is_public(path: str) -> bool:
    if path in _PUBLIC_PATHS:
        return True
    return any(path == p or path.startswith(p + "/") for p in _PUBLIC_PREFIXES)


@dataclass(frozen=True, slots=True)
class AuthFailure:
    """A structured auth failure that maps 1:1 to an HTTP error.

    ``status`` is the HTTP status code (401 for a missing/invalid token,
    403 for a tenant mismatch). ``reason`` is the machine-readable slug
    surfaced under ``ProblemDetail.code``.
    """

    status: int
    message: str
    reason: str


def build_verifier(settings: Settings) -> TokenVerifier:
    """Instantiate the verifier named by ``settings.auth_mode``.

    - ``"dev"`` -> :class:`cf_auth.AllowAllVerifier` (accepts any token,
      tenant from hints).
    - ``"keycloak"`` -> :class:`cf_auth.KeycloakOIDCVerifier` pinned to
      the configured realm. Requires ``keycloak_issuer`` and
      ``keycloak_audience``.
    """
    if settings.auth_mode == "dev":
        return AllowAllVerifier()
    if settings.auth_mode == "keycloak":
        if not settings.keycloak_issuer or not settings.keycloak_audience:
            raise RuntimeError(
                "auth_mode='keycloak' requires CF_CONTROL_KEYCLOAK_ISSUER "
                "and CF_CONTROL_KEYCLOAK_AUDIENCE to be set"
            )
        realm = KeycloakRealmConfig(
            issuer=settings.keycloak_issuer,
            audience=settings.keycloak_audience,
            tenant_claim=settings.keycloak_tenant_claim,
            jwks_uri=settings.keycloak_jwks_uri or None,
            leeway_seconds=settings.keycloak_leeway_seconds,
        )
        return KeycloakOIDCVerifier(realm)
    raise RuntimeError(f"unknown auth_mode: {settings.auth_mode!r}")


def _bearer_from_header(authorization_header: str | None) -> str | None:
    if not authorization_header:
        return None
    scheme, _, token = authorization_header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


# ---------------------------------------------------------------------------
# Personal access tokens (Phase 4)
# ---------------------------------------------------------------------------
#
# Machine callers (CI, scripts) present an opaque PAT instead of an OIDC
# JWT. The plaintext is ``cfp_<random>`` (see routers/pat.py); we hash it
# with the *same* SHA-256 the issuer used and look it up by digest, so no
# plaintext is ever persisted or logged.
_PAT_PREFIX = "cfp_"


def _hash_pat(plaintext: str) -> str:
    """SHA-256 hex digest, matching ``routers.pat._hash_token``."""

    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


async def _principal_from_pat(
    pat_lookup: PatLookup,
    bearer: str,
    tenant_header: str | None,
) -> VerifiedPrincipal | AuthFailure:
    """Resolve a ``cfp_`` bearer against the PAT store.

    Returns a :class:`cf_auth.VerifiedPrincipal` carrying the PAT's
    tenant / subject / scopes, or an :class:`AuthFailure` if the token is
    unknown, revoked, expired, or targets a tenant the caller may not act
    for.
    """

    record = await pat_lookup(_hash_pat(bearer))
    if record is None:
        return AuthFailure(
            status=HTTPStatus.UNAUTHORIZED,
            message="personal access token is not recognised",
            reason="invalid_pat",
        )
    if record.revoked_at is not None:
        return AuthFailure(
            status=HTTPStatus.UNAUTHORIZED,
            message="personal access token has been revoked",
            reason="pat_revoked",
        )
    if record.expires_at is not None:
        # SQL backends may hand back a naive datetime; treat it as UTC so
        # the comparison never raises on a tz mismatch.
        expires_at = record.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            return AuthFailure(
                status=HTTPStatus.UNAUTHORIZED,
                message="personal access token has expired",
                reason="pat_expired",
            )
    if tenant_header and tenant_header != record.tenant_id:
        return AuthFailure(
            status=HTTPStatus.FORBIDDEN,
            message=(
                f"tenant header {tenant_header!r} does not match token "
                f"tenant {record.tenant_id!r}"
            ),
            reason="tenant_mismatch",
        )
    return VerifiedPrincipal(
        tenant=record.tenant_id,
        subject=record.subject,
        scopes=frozenset(record.scopes),
        audience=("cf-control",),
        issuer="cf-pat",
        claims={"_verifier": "pat", "pat_id": record.id},
    )


async def _resolve_keycloak(
    verifier: TokenVerifier, bearer: str | None, tenant_header: str | None
) -> VerifiedPrincipal | AuthFailure:
    """Verify an OIDC bearer in keycloak mode; enforce tenant match."""

    if not bearer:
        return AuthFailure(
            status=HTTPStatus.UNAUTHORIZED,
            message="Authorization: Bearer <token> is required",
            reason="missing_bearer",
        )
    try:
        principal = await verifier.verify(bearer)
    except TokenVerificationError as exc:
        return AuthFailure(
            status=HTTPStatus.UNAUTHORIZED,
            message=exc.message,
            reason=exc.reason_code,
        )
    if tenant_header and tenant_header != principal.tenant:
        return AuthFailure(
            status=HTTPStatus.FORBIDDEN,
            message=(
                f"tenant header {tenant_header!r} does not match token "
                f"tenant {principal.tenant!r}"
            ),
            reason="tenant_mismatch",
        )
    return principal


async def resolve_principal(
    *,
    verifier: TokenVerifier,
    settings: Settings,
    authorization_header: str | None,
    tenant_header: str | None,
    principal_hint: str | None = None,
    pat_lookup: PatLookup | None = None,
) -> VerifiedPrincipal | AuthFailure:
    """Verify a request and return a principal or a structured failure.

    Transport-agnostic on purpose: the middleware hands us the headers it
    cares about and gets back either a :class:`cf_auth.VerifiedPrincipal`
    or an :class:`AuthFailure`.

    A ``cfp_`` bearer is resolved against the PAT store (``pat_lookup``)
    in *both* modes, so machine callers get real tenant/scope isolation
    even in dev. Otherwise: dev mode never fails on a missing token — it
    synthesises a principal (tenant from ``tenant_header`` else ``dev``;
    subject from ``principal_hint`` else ``anonymous``) so today's
    header-less callers keep working. Keycloak mode requires a valid
    bearer and enforces that any tenant header matches the token's tenant.
    """
    bearer = _bearer_from_header(authorization_header)

    # PAT path first: an opaque ``cfp_`` token is never a JWT, so don't
    # hand it to the OIDC verifier.
    if bearer and bearer.startswith(_PAT_PREFIX):
        if pat_lookup is None:
            return AuthFailure(
                status=HTTPStatus.UNAUTHORIZED,
                message="personal access tokens are not accepted here",
                reason="pat_unsupported",
            )
        return await _principal_from_pat(pat_lookup, bearer, tenant_header)

    if settings.auth_mode == "dev":
        hints: dict[str, str] = {"subject": principal_hint or "anonymous"}
        if tenant_header:
            hints["tenant"] = tenant_header
        return await verifier.verify(bearer or "dev-token", hints=hints)

    return await _resolve_keycloak(verifier, bearer, tenant_header)


def _failure_response(failure: AuthFailure) -> JSONResponse:
    is_unauthorized = failure.status == HTTPStatus.UNAUTHORIZED
    title = "Unauthorized" if is_unauthorized else "Forbidden"
    problem = ProblemDetail(
        title=title, detail=failure.message, code=failure.reason
    )
    headers = {"WWW-Authenticate": "Bearer"} if is_unauthorized else None
    return JSONResponse(
        status_code=failure.status,
        content=problem.model_dump(mode="json"),
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


def install_auth_middleware(
    app: FastAPI, *, settings: Settings, verifier: TokenVerifier
) -> None:
    """Register the HTTP auth middleware on ``app``.

    Runs once per request (except CORS preflight and public paths),
    stashing the resolved principal on ``request.state.principal`` so
    downstream dependencies (``deps.get_principal`` / ``caller_identity``)
    read a *verified* identity instead of a spoofable header. In keycloak
    mode a missing/invalid token short-circuits with a 401/403.
    """

    @app.middleware("http")
    async def _auth(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # CORS preflight carries no Authorization header; let it through
        # so the browser's OPTIONS check succeeds.
        if request.method == "OPTIONS" or _is_public(request.url.path):
            return await call_next(request)

        # Machine callers authenticate with a PAT resolved against the
        # repository; grab its by-hash lookup if the backend exposes one.
        repository = getattr(request.app.state, "repository", None)
        pat_lookup = getattr(repository, "get_pat_by_hash", None)

        result = await resolve_principal(
            verifier=verifier,
            settings=settings,
            authorization_header=request.headers.get("Authorization"),
            tenant_header=(
                request.headers.get("X-Tenant-Id")
                or request.headers.get("X-CF-Tenant")
            ),
            principal_hint=request.headers.get("X-CF-Principal"),
            pat_lookup=pat_lookup,
        )
        if isinstance(result, AuthFailure):
            return _failure_response(result)
        request.state.principal = result
        return await call_next(request)


__all__ = [
    "AuthFailure",
    "build_verifier",
    "install_auth_middleware",
    "resolve_principal",
]

"""OAuth 2.1 resource-server wiring for northbound-mcp (Phase 8).

This module lives between the FastAPI ASGI transport and the JSON-RPC
handlers. It is intentionally tiny:

- ``resolve_principal`` turns an incoming HTTP request into a
  :class:`cf_auth.VerifiedPrincipal` according to ``settings.auth_mode``.
- ``scope_for_tool`` names the OAuth scope required to call a given
  tool.
- ``principal_can_call`` decides whether a verified principal has that
  scope (or its connector-wide wildcard).

The dependency deliberately does **not** raise ``HTTPException``. MCP
speaks JSON-RPC end-to-end, so an auth failure has to surface as a
JSON-RPC error envelope, not a bare HTTP 401 — the caller reaches into
:class:`AuthFailure` to build the right response.
"""

from __future__ import annotations

from dataclasses import dataclass

from cf_auth import (
    AllowAllVerifier,
    KeycloakOIDCVerifier,
    KeycloakRealmConfig,
    TokenVerificationError,
    TokenVerifier,
    VerifiedPrincipal,
)

from northbound_mcp.settings import Settings


@dataclass(frozen=True, slots=True)
class AuthFailure:
    """Structured auth failure surfaced to the JSON-RPC layer.

    ``code`` is the JSON-RPC error code we want emitted (UNAUTHORIZED or
    FORBIDDEN). ``reason`` is the machine-readable reason code from
    ``cf_auth`` (or ``"missing_bearer"`` / ``"tenant_mismatch"``).
    """

    code: int
    message: str
    reason: str


def build_verifier(settings: Settings) -> TokenVerifier:
    """Instantiate the verifier named by ``settings.auth_mode``.

    - ``"dev"`` → :class:`AllowAllVerifier`. Accepts any bearer token
      (including none) and reads the tenant from ``X-CF-Tenant``.
    - ``"keycloak"`` → :class:`KeycloakOIDCVerifier` pinned to the
      configured realm. Requires the ``[oidc]`` extras to be installed;
      the failure surfaces as ``RuntimeError`` on first ``verify`` call
      rather than at import time.
    """
    if settings.auth_mode == "dev":
        return AllowAllVerifier()
    if settings.auth_mode == "keycloak":
        if not settings.keycloak_issuer or not settings.keycloak_audience:
            raise RuntimeError(
                "auth_mode='keycloak' requires keycloak_issuer and "
                "keycloak_audience to be set"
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


def scope_for_tool(tool_name: str) -> str:
    """Return the OAuth scope a caller needs to invoke ``tool_name``.

    Both the primary (``<connector>__<capability>``) and legacy
    (``<connector>.<capability>``) forms map to the same scope, because
    the scope names the *capability* not its wire alias.
    """
    return f"mcp:call:{tool_name}"


def _connector_from_tool(tool_name: str) -> str | None:
    """Extract the connector name from either the primary or legacy form."""
    if "__" in tool_name:
        return tool_name.split("__", 1)[0]
    if "." in tool_name:
        return tool_name.split(".", 1)[0]
    return None


def principal_can_call(
    principal: VerifiedPrincipal, tool_name: str, *, connector: str
) -> bool:
    """Return True iff ``principal`` has scope to call ``tool_name``.

    Matching rules (checked in order):

    1. Exact-scope match on the primary form: ``mcp:call:{connector}__{cap}``.
    2. Exact-scope match on the legacy form: ``mcp:call:{connector}.{cap}``
       (so tokens minted against the Phase 5.5 scope names keep working).
    3. Connector-wide wildcard: ``mcp:call:{connector}__*``.
    4. Server-wide wildcard: ``mcp:call:*``.
    """
    # Normalise: build both primary and legacy scope names for the
    # capability being called so a token minted with either form works.
    if "__" in tool_name:
        capability = tool_name.split("__", 1)[1]
    elif "." in tool_name:
        capability = tool_name.split(".", 1)[1]
    else:
        return False
    candidates = {
        f"mcp:call:{connector}__{capability}",
        f"mcp:call:{connector}.{capability}",
        f"mcp:call:{connector}__*",
        "mcp:call:*",
    }
    return bool(principal.scopes & candidates)


def principal_can_list_tool(
    principal: VerifiedPrincipal, tool_name: str
) -> bool:
    """Return True iff the principal has any scope that permits calling.

    Used by ``tools/list`` to hide tools the caller could never
    ``tools/call`` anyway. In dev mode the principal has an empty scope
    set — see :func:`filter_tools_for_principal` which respects that.
    """
    connector = _connector_from_tool(tool_name)
    if connector is None:
        return False
    return principal_can_call(principal, tool_name, connector=connector)


async def resolve_principal(
    *,
    verifier: TokenVerifier,
    settings: Settings,
    authorization_header: str | None,
    tenant_header: str | None,
) -> VerifiedPrincipal | AuthFailure:
    """Verify the incoming request and return a principal or a failure.

    The function is transport-agnostic on purpose: the FastAPI route
    hands us the two headers it cares about, and we return either the
    principal or a structured :class:`AuthFailure` that maps 1:1 to a
    JSON-RPC error envelope.
    """
    bearer: str | None = None
    if authorization_header:
        parts = authorization_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            bearer = parts[1].strip()

    if settings.auth_mode == "dev":
        # Dev mode: verifier accepts anything; we still populate the
        # principal via ``hints`` so scope checks (usually a no-op in
        # dev) can look at the same object as production.
        if not tenant_header:
            return AuthFailure(
                code=-32003,
                message="X-CF-Tenant header is required in dev mode",
                reason="missing_tenant",
            )
        principal = await verifier.verify(
            bearer or "dev-token", hints={"tenant": tenant_header}
        )
        return principal

    # Production: bearer is mandatory.
    if not bearer:
        return AuthFailure(
            code=-32003,
            message="Authorization: Bearer <token> is required",
            reason="missing_bearer",
        )
    try:
        principal = await verifier.verify(bearer)
    except TokenVerificationError as exc:
        return AuthFailure(
            code=-32003,
            message=exc.message,
            reason=exc.reason_code,
        )

    # If the caller also sent X-CF-Tenant, it MUST match the token.
    if tenant_header and tenant_header != principal.tenant:
        return AuthFailure(
            code=-32004,
            message=(
                f"X-CF-Tenant header {tenant_header!r} does not match "
                f"token tenant {principal.tenant!r}"
            ),
            reason="tenant_mismatch",
        )
    return principal


__all__ = [
    "AuthFailure",
    "build_verifier",
    "principal_can_call",
    "principal_can_list_tool",
    "resolve_principal",
    "scope_for_tool",
]

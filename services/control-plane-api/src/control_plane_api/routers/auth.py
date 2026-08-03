"""Phase 4 — OIDC token-exchange broker.

The web console runs an authorization-code + PKCE flow against Keycloak
but must never hold the confidential client secret. After the IdP
redirects back to ``/auth/callback`` the console POSTs the authorization
code here; this endpoint completes the exchange *server-side* against
Keycloak's token endpoint and returns only the access token.

Why a broker instead of the browser calling Keycloak directly:

- The client secret (for confidential clients) stays on the server.
- The console talks to a single origin (this API), so CORS/CSP stay
  simple.
- We can shape the response down to what the SPA needs and drop the
  refresh token so it never lands in the browser.

Public endpoint: it runs *before* a session exists, so it is on the auth
middleware's public-path allowlist (see ``control_plane_api.auth``). It
is a no-op unless ``auth_mode == "keycloak"``.

See docs/architecture/auth_pcid_like_flow.md §"Phase 4" and the console's
``web-console/src/routes/auth.callback.tsx``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from control_plane_api.http_errors import (
    BAD_GATEWAY,
    BAD_REQUEST,
    UNAUTHORIZED,
    merge,
)
from control_plane_api.settings import get_settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    from control_plane_api.settings import Settings

router = APIRouter(prefix="/v1/auth", tags=["auth"])

# httpx timeout for the upstream token call. Kept short: the browser is
# waiting synchronously on the sign-in, and Keycloak's token endpoint is
# a local network hop in every supported topology.
_TOKEN_TIMEOUT_SECONDS = 10.0


class TokenExchangeRequest(BaseModel):
    """The console's token-exchange request (mirrors ``auth.callback.tsx``)."""

    grant_type: str = "authorization_code"
    code: str = Field(..., min_length=1)
    redirect_uri: str = Field(..., min_length=1)
    #: PKCE verifier stashed by the ``/login`` initiator. Optional so a
    #: confidential (non-PKCE) client still works.
    code_verifier: str | None = None
    #: Opaque return-to state; accepted so the body validates but never
    #: forwarded to the IdP.
    state: str | None = None


class TokenExchangeResponse(BaseModel):
    """The subset of the token response the console actually consumes.

    The refresh token is deliberately *not* forwarded — the console keeps
    the access token in memory only and re-runs the OIDC dance on reload.
    """

    access_token: str
    token_type: str = "Bearer"
    expires_in: int | None = None
    scope: str | None = None


def _token_endpoint(settings: Settings) -> str:
    if settings.keycloak_token_endpoint:
        return settings.keycloak_token_endpoint
    return f"{settings.keycloak_issuer.rstrip('/')}/protocol/openid-connect/token"


def _idp_error_detail(resp: httpx.Response) -> str:
    """Extract a concise, safe error string from a non-2xx IdP response."""

    try:
        payload = resp.json()
    except ValueError:
        return f"identity provider rejected the code (HTTP {resp.status_code})"
    if isinstance(payload, dict):
        description = payload.get("error_description") or payload.get("error")
        if isinstance(description, str) and description:
            return description
    return f"identity provider rejected the code (HTTP {resp.status_code})"


@router.post(
    "/token",
    response_model=TokenExchangeResponse,
    responses=merge(BAD_REQUEST, UNAUTHORIZED, BAD_GATEWAY),
    summary="Exchange an OIDC authorization code for an access token",
)
async def exchange_token(
    body: TokenExchangeRequest, request: Request
) -> TokenExchangeResponse:
    """Broker the authorization-code exchange with Keycloak."""

    settings = get_settings()
    if settings.auth_mode != "keycloak":
        raise HTTPException(
            status.HTTP_501_NOT_IMPLEMENTED,
            detail="token exchange is only available when auth_mode='keycloak'",
        )
    if body.grant_type != "authorization_code":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="only grant_type=authorization_code is supported",
        )
    if not settings.keycloak_client_id or not settings.keycloak_issuer:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="keycloak client is not configured on the control plane",
        )

    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": body.code,
        "redirect_uri": body.redirect_uri,
        "client_id": settings.keycloak_client_id,
    }
    if settings.keycloak_client_secret:
        form["client_secret"] = settings.keycloak_client_secret
    if body.code_verifier:
        form["code_verifier"] = body.code_verifier

    # Tests inject a mock-transport client via ``app.state.oidc_http_client``;
    # production creates (and closes) a short-lived client per exchange.
    injected = getattr(request.app.state, "oidc_http_client", None)
    client = injected or httpx.AsyncClient(timeout=_TOKEN_TIMEOUT_SECONDS)
    try:
        resp = await client.post(
            _token_endpoint(settings),
            data=form,
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"identity provider unreachable: {exc}",
        ) from exc
    finally:
        if injected is None:
            await client.aclose()

    if resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail=_idp_error_detail(resp)
        )

    try:
        data = resp.json()
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail="identity provider returned a non-JSON token response",
        ) from exc

    access_token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(access_token, str) or not access_token:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail="identity provider returned no access_token",
        )
    return TokenExchangeResponse(
        access_token=access_token,
        token_type=data.get("token_type") or "Bearer",
        expires_in=data.get("expires_in"),
        scope=data.get("scope"),
    )


__all__ = ["router"]

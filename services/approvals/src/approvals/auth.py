"""Who may record an approval decision (P4).

Until now ``POST /v1/approvals/{id}/decision`` had no authentication and took
the approver's identity from the request body. Two things were therefore
unenforceable: that a decision came from someone entitled to make it, and that
the ``approver_subject`` on the audit chain was really who decided. The second
is the worse of the two — an approval plane whose audit trail can be authored
by the caller records consent that never happened.

This module closes both. In ``keycloak`` mode a decision requires a verified
bearer token, the approver is taken from the token's ``sub`` (never the body),
an optional scope gates the action, and — on by default — the approver must
belong to the approval's own tenant.

Why ``dev`` still exists
------------------------
The local stack, the service's own tests, and the console's e2e flow all
POST decisions without a token. Defaulting to ``keycloak`` would break them on
upgrade, and a security control that arrives as a broken deployment tends to
get reverted rather than configured. So ``dev`` keeps the old behaviour, but it
is no longer *silent*: the service warns at boot and reports the mode on
``/v1/approvals/health``, so "are decisions authenticated here?" has an answer
an operator can read rather than infer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from cf_auth import (
    KeycloakOIDCVerifier,
    KeycloakRealmConfig,
    TokenVerificationError,
)
from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)

DEV = "dev"
KEYCLOAK = "keycloak"


@dataclass(frozen=True, slots=True)
class Approver:
    """The identity credited with a decision."""

    subject: str
    tenant: str | None = None
    #: False in ``dev`` mode, where the subject is self-asserted. Carried so
    #: the audit record can distinguish a verified approver from a claimed
    #: one instead of presenting both as equally trustworthy.
    verified: bool = False


def build_verifier(settings: Any) -> Any | None:
    """The token verifier for the configured mode, or ``None`` in dev."""

    if settings.auth_mode != KEYCLOAK:
        logger.warning(
            "approvals decision endpoint is UNAUTHENTICATED (auth_mode=%s): "
            "any caller that can reach it may record a decision, and the "
            "approver identity is self-asserted. Set "
            "CF_APPROVALS_AUTH_MODE=keycloak in any shared deployment.",
            settings.auth_mode,
        )
        return None

    missing = [
        name
        for name in ("keycloak_issuer", "keycloak_audience")
        if not getattr(settings, name, None)
    ]
    if missing:
        # Fail at boot, not per request. A service configured to authenticate
        # but unable to must not start and quietly accept everything.
        raise ValueError(
            "auth_mode=keycloak requires "
            + ", ".join(f"CF_APPROVALS_{n.upper()}" for n in missing)
        )

    realm = KeycloakRealmConfig(
        issuer=settings.keycloak_issuer,
        audience=settings.keycloak_audience,
        tenant_claim=settings.keycloak_tenant_claim,
        jwks_uri=settings.keycloak_jwks_url,
    )
    logger.info(
        "approvals decisions require a verified token (issuer=%s, scope=%s)",
        realm.issuer,
        settings.approver_scope or "<none>",
    )
    return KeycloakOIDCVerifier(realm)


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="a bearer token is required to record a decision",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token.strip()


async def resolve_approver(
    request: Request,
    *,
    settings: Any,
    verifier: Any | None,
    claimed_subject: str,
) -> Approver:
    """The verified approver, or the claimed one in dev mode.

    ``claimed_subject`` is the body's ``approver_subject``. In keycloak mode it
    is **not** trusted: the token's subject wins, and a body that names a
    *different* person is rejected outright rather than silently corrected,
    because that mismatch is either a confused client or an attempt to write
    someone else's name onto a decision.
    """

    if verifier is None:
        return Approver(subject=claimed_subject, verified=False)

    token = _bearer(request)
    try:
        principal = await verifier.verify(token, hints=_hints(request))
    except TokenVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"token verification failed: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    required = settings.approver_scope
    if required and not principal.has_scope(required):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"token lacks the {required!r} scope required to decide",
        )

    if claimed_subject and claimed_subject != principal.subject:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "approver_subject does not match the authenticated subject; "
                "a decision is always recorded against the caller"
            ),
        )

    return Approver(subject=principal.subject, tenant=principal.tenant, verified=True)


def assert_may_decide(approver: Approver, *, tenant: str, settings: Any) -> None:
    """Reject an approver who may not decide for *tenant*.

    Cross-tenant approval is the failure that matters most on this endpoint:
    every other plane isolates tenants, and an approver in one tenant
    authorising a write into another would route around all of it.
    """

    if not settings.enforce_tenant_match or not approver.verified:
        return
    if approver.tenant and approver.tenant != tenant:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"approver belongs to tenant {approver.tenant!r} and cannot "
                f"decide an approval for {tenant!r}"
            ),
        )


def _hints(request: Request) -> dict[str, str]:
    """Per-request hints for the dev verifier (ignored by the OIDC one)."""

    tenant = request.headers.get("x-cf-tenant")
    return {"tenant": tenant} if tenant else {}


__all__ = [
    "DEV",
    "KEYCLOAK",
    "Approver",
    "assert_may_decide",
    "build_verifier",
    "resolve_approver",
]

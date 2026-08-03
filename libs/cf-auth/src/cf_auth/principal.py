"""The result of a successful token verification.

``VerifiedPrincipal`` is the *only* thing an MCP handler ever sees after
the OAuth 2.1 resource-server check completes. It intentionally does
**not** carry the raw bearer token — see the anti-token-passthrough
invariant in ``docs/architecture/mcp-tool-plane.md``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class VerifiedPrincipal(BaseModel):
    """A caller whose token has been verified.

    Attributes:
        tenant: The tenant this principal is acting for. Resolved from
            the token's ``cf_tenant`` claim (Keycloak client mapper) or
            from a per-realm mapping table for tenants that share a
            realm.
        subject: The ``sub`` claim — stable per-user or per-service
            identifier issued by the IdP.
        scopes: The parsed ``scope`` claim as a frozenset. Space-
            separated OAuth 2.1 scopes; higher layers check for the
            ``mcp:call:<connector>__<capability>`` shape.
        audience: The ``aud`` claim as verified — always contains at
            least one entry.
        issuer: The ``iss`` claim as verified.
        claims: The full decoded JWT payload. Kept for audit logging
            and for policy plane (Phase 9) inspection; MUST NOT be
            forwarded to a downstream connector.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant: str = Field(..., min_length=1)
    subject: str = Field(..., min_length=1)
    scopes: frozenset[str] = Field(default_factory=frozenset)
    audience: tuple[str, ...] = Field(..., min_length=1)
    issuer: str = Field(..., min_length=1)
    claims: dict[str, Any] = Field(default_factory=dict)

    def has_scope(self, required: str) -> bool:
        """Return True iff ``required`` is present in ``scopes``.

        Exact match only — wildcard handling lives at the authorization
        layer, not the principal.
        """
        return required in self.scopes


__all__ = ["VerifiedPrincipal"]

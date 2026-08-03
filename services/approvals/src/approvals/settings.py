"""Environment-driven configuration for :mod:`services.approvals`.

Kept intentionally small: the service holds *state* and a *channel
chain*; concrete adapters (Teams / Slack / stdout) are wired at
``create_app`` time so ops can compose them without editing this file.
"""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration."""

    model_config = SettingsConfigDict(
        env_prefix="CF_APPROVALS_",
        env_file=None,
        extra="ignore",
    )

    # Durable approval store (B.M4). When set, pending requests and
    # recorded decisions are backed by SQL so the approver quorum and
    # audit trail survive a restart; unset/empty falls back to the
    # in-memory store. Value is a SQLAlchemy async URL, e.g.
    # ``postgresql+asyncpg://cf:cf@postgres:5432/cf``.
    database_url: str | None = Field(default=None)

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        # Compose passes an empty string as the "in-memory" escape hatch;
        # treat "" the same as unset so callers only check ``is None``.
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    # Default TTL for a new approval when the caller does not set one.
    # 15 min matches the Phase 11 exit criterion: a Gate.HUMAN card
    # that no one clicks in 15 minutes becomes a deny.
    default_ttl_seconds: int = Field(default=900, ge=30, le=24 * 3600)

    # Signed-token lifetime once minted. Deliberately short so a
    # replay-captured token cannot be redeemed hours later; the runtime
    # worker resumes the run near-instantly once the bus event lands.
    token_ttl_seconds: int = Field(default=300, ge=30, le=3600)

    # Bus subject prefix. Grants land on ``{prefix}.granted``, denies
    # on ``{prefix}.denied``. Matches the runtime worker's Phase 11
    # subscribe target.
    bus_subject_prefix: str = Field(default="cf.approvals", min_length=1)

    # Signing key material for :class:`ApprovalTokenSigner`. The active
    # key id must be present in the mapping; keys are hex-encoded
    # 32-byte secrets so the env is 12-factor-friendly.
    signing_active_kid: str = Field(default="dev", min_length=1)
    signing_keys_hex: dict[str, str] = Field(
        default_factory=lambda: {"dev": "00" * 32}
    )

    # ---------------------------------------------------------------- auth
    # Who may record a decision. Until P4 the decision endpoint had no
    # authentication at all and trusted the ``approver_subject`` in the
    # request body, which made both the control ("only an authorised human
    # approves") and the audit trail ("this human approved") unenforceable.
    #
    # ``dev`` preserves that permissive behaviour for the local stack and is
    # still the default so existing deployments and tests do not break on
    # upgrade — but the service now logs a warning at boot, and the mode is
    # reported by ``/v1/approvals/health`` so it cannot be permissive
    # unnoticed. ``keycloak`` verifies a bearer token and takes the approver
    # identity from it.
    auth_mode: str = Field(default="dev", pattern=r"^(dev|keycloak)$")

    keycloak_issuer: str | None = None
    keycloak_audience: str | None = None
    keycloak_jwks_url: str | None = None
    keycloak_tenant_claim: str = "cf_tenant"

    # Scope a token must carry to record a decision. Empty disables the
    # check, leaving authentication without authorisation — fine for a
    # single-team deployment, wrong for a shared one.
    approver_scope: str = "cf:approvals:decide"

    # Whether an approver must belong to the approval's own tenant. On by
    # default: cross-tenant approval is the failure that matters most here,
    # since an approver in one tenant authorising a write into another
    # breaks the isolation the rest of the platform enforces.
    enforce_tenant_match: bool = True

    @field_validator(
        "keycloak_issuer",
        "keycloak_audience",
        "keycloak_jwks_url",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, v: object) -> object:
        # Compose writes an empty string for an unset variable; treat it as
        # unset so callers only ever check ``is None``.
        if isinstance(v, str) and v.strip() == "":
            return None
        return v


__all__ = ["Settings"]

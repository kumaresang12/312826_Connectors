"""Auth-broker protocol and shared types.

Phase 10 introduces the broker plane: connectors never see raw client
credentials, static passwords, or STS API calls; they call
``ctx.secrets.resolve(ref)`` (SDK contract from Phase 2) and the
runtime's ``SecretResolver`` internally delegates to an ``AuthBroker``
that mints per-run credentials.

This module defines:

- :class:`MintRequest` -- the input to :meth:`AuthBroker.mint`.
- :class:`BrokeredCredential` -- the output. Carries a ``kind`` (which
  auth profile produced it), a ``value`` (typed payload), and lease
  metadata (id, ``expires_at``, ``renewable``).
- :class:`AuthBroker` -- the ``Protocol`` every implementation
  satisfies. There are exactly four operations: ``mint``, ``renew``,
  ``revoke``, ``supported_profiles``.

The protocol lives here in ``cf-auth`` rather than in the runtime
worker so tests, chaos harnesses, and future services (approvals,
scheduler) can share one credential-shape vocabulary.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field

from cf_core import AuthProfile, SecretRef
from cf_core._base import CFModel

# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class MintRequest(CFModel):
    """Everything a broker needs to mint a per-run credential.

    Kept deliberately narrow: the broker MUST NOT reach back into the
    control plane, the run request, or the plugin. If a field isn't on
    ``MintRequest``, the broker doesn't get it -- that keeps the blast
    radius of a compromised broker tightly bounded.
    """

    tenant: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    ref: SecretRef
    # Optional per-call overrides. Broker implementations may honour
    # ``ttl_seconds`` when the backend supports it (Vault dynamic DB /
    # STS). ``None`` means broker default.
    ttl_seconds: int | None = Field(default=None, ge=1, le=24 * 60 * 60)


CredentialKind = Literal[
    "bearer_token",  # oauth2_client_credentials -> raw access token
    "aws_sts",       # aws_iam_sts -> access_key + secret_key + session_token
    "database_dsn",  # vault_dynamic (database) -> username + password + DSN
    "pki_cert",      # vault_dynamic (PKI) -> certificate + private_key
    "api_key",       # api_key -> opaque string from KV
]


class BrokeredCredential(CFModel):
    """A per-run credential minted by an :class:`AuthBroker`.

    ``value`` is intentionally typed as ``Any`` because the shape
    depends on ``kind``:

    - ``bearer_token``: ``str`` -- the raw access token.
    - ``aws_sts``:      ``{access_key, secret_key, session_token}``.
    - ``database_dsn``: ``{username, password, dsn?}``.
    - ``pki_cert``:     ``{certificate, private_key, ca_chain?}``.
    - ``api_key``:      ``str``.

    Lease metadata:

    - ``lease_id`` is present when the backend supports revocation;
      ``None`` for pure OAuth tokens and static KV reads.
    - ``expires_at`` is the earliest wall-clock instant at which the
      caller must have renewed or re-minted. Static KV reads set this
      to ``None`` -- they're valid until the operator rotates them.
    - ``renewable`` says whether :meth:`AuthBroker.renew` can extend
      the lease. Static KV reads set this to ``False``.
    """

    kind: CredentialKind
    value: Any
    lease_id: str | None = None
    expires_at: datetime | None = None
    renewable: bool = False

    @property
    def as_bearer(self) -> str:
        """Return the credential as a bearer-token string, or raise."""
        if self.kind == "bearer_token" and isinstance(self.value, str):
            return self.value
        if self.kind == "api_key" and isinstance(self.value, str):
            return self.value
        raise TypeError(
            f"credential of kind {self.kind!r} cannot be used as a bearer token"
        )


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class AuthBroker(Protocol):
    """The four operations every broker implementation supports.

    Implementations must be safe to share across concurrent tasks
    (``mint`` may be called from many run coroutines at once). Caching
    is at the broker's discretion -- the runtime does not assume
    idempotency of ``mint``.
    """

    async def mint(self, request: MintRequest) -> BrokeredCredential:
        """Mint a fresh credential for ``request``."""
        ...  # pragma: no cover - protocol

    async def renew(self, credential: BrokeredCredential) -> BrokeredCredential:
        """Extend ``credential``'s lease; return the (possibly new) credential.

        Raises :class:`LeaseRevokedError` if the lease no longer exists;
        callers should react by minting a fresh credential.
        """
        ...  # pragma: no cover - protocol

    async def revoke(self, credential: BrokeredCredential) -> None:
        """Revoke ``credential``'s lease. Safe to call multiple times."""
        ...  # pragma: no cover - protocol

    async def supported_profiles(self) -> set[AuthProfile]:
        """Return the set of :data:`AuthProfile` values this broker mints.

        The runtime checks a manifest's declared profiles against this
        set at deploy time so misconfigurations fail fast rather than
        at first run.
        """
        ...  # pragma: no cover - protocol


__all__ = [
    "AuthBroker",
    "BrokeredCredential",
    "CredentialKind",
    "MintRequest",
]

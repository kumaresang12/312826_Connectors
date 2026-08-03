"""Structured exceptions raised by token verifiers.

Every exception is a subclass of :class:`TokenVerificationError` so the
MCP layer can catch one type and translate to a JSON-RPC ``-32003``.
Distinct subclasses exist so tests and audit logs can assert on the
*reason* without parsing messages.
"""

from __future__ import annotations


class TokenVerificationError(Exception):
    """Base for every failure mode a :class:`TokenVerifier` can raise.

    ``reason_code`` is a stable machine identifier used by audit logs
    and metrics; ``message`` is a human-readable string safe to bubble
    into JSON-RPC ``error.message``.
    """

    reason_code: str = "invalid_token"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidTokenError(TokenVerificationError):
    """The token could not be parsed or its signature did not verify."""

    reason_code = "invalid_token"


class ExpiredTokenError(TokenVerificationError):
    """The token is well-formed but its ``exp`` claim is in the past."""

    reason_code = "token_expired"


class AudienceMismatchError(TokenVerificationError):
    """The token's ``aud`` did not include the expected resource."""

    reason_code = "audience_mismatch"


class IssuerMismatchError(TokenVerificationError):
    """The token's ``iss`` did not match the configured issuer URL."""

    reason_code = "issuer_mismatch"


class ScopeInsufficientError(TokenVerificationError):
    """The token verified but did not carry a required scope.

    Raised by higher-layer authorization checks (not by the verifier
    itself); lives here so callers only import from one place.
    """

    reason_code = "scope_insufficient"


__all__ = [
    "AudienceMismatchError",
    "ExpiredTokenError",
    "InvalidTokenError",
    "IssuerMismatchError",
    "ScopeInsufficientError",
    "TokenVerificationError",
]


# ---------------------------------------------------------------------------
# Phase 10 — auth-broker error taxonomy
# ---------------------------------------------------------------------------


class AuthBrokerError(Exception):
    """Base for every broker-side failure.

    Distinct subclasses let the runtime distinguish retryable Vault
    unavailability (`BrokerUnavailableError`) from a hard credential
    misconfiguration (`ProfileNotSupportedError`) without parsing
    strings. The reason code is emitted on the
    `cf_vault_mint_failures_total` counter.
    """

    reason_code: str = "broker_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class BrokerUnavailableError(AuthBrokerError):
    """Vault (or the broker's HTTP dependency) could not be reached.

    The runtime translates this to `RetryableError` so the worker
    re-enqueues the run rather than dead-lettering.
    """

    reason_code = "broker_unavailable"


class ProfileNotSupportedError(AuthBrokerError):
    """The broker instance was asked for a profile it doesn't implement.

    Almost always a manifest error: a connector declared
    ``auth_profile=aws_iam_sts`` but the deployment plugged in a broker
    that only supports ``api_key``. Terminal (non-retryable).
    """

    reason_code = "profile_not_supported"


class CredentialMintError(AuthBrokerError):
    """The broker reached its backend but the mint itself failed.

    E.g. Vault returned 403 on the STS role, or the OAuth token
    endpoint returned ``invalid_client``. Terminal by default; callers
    can retry after fixing the underlying credential.
    """

    reason_code = "credential_mint_failed"


class LeaseRevokedError(AuthBrokerError):
    """An in-flight lease was revoked out-of-band.

    Raised by `AuthBroker.renew` when the backing lease no longer
    exists. The runtime handles this by discarding the cached
    credential and re-minting once; if the second mint also fails the
    error surfaces as terminal.
    """

    reason_code = "lease_revoked"


__all__ += [
    "AuthBrokerError",
    "BrokerUnavailableError",
    "CredentialMintError",
    "LeaseRevokedError",
    "ProfileNotSupportedError",
]

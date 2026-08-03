"""Structured exceptions raised by the approval plane.

Every exception is a subclass of :class:`ApprovalError` so the runtime
worker and the approvals service can catch a single type. Subclasses
carry a stable ``reason_code`` (used by audit rows and metrics) so
tests never have to parse messages.

Mirrors the pattern in ``cf_auth.errors``.
"""

from __future__ import annotations


class ApprovalError(Exception):
    """Base for every approval-plane failure."""

    reason_code: str = "approval_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------------------
# Token codec errors
# ---------------------------------------------------------------------------


class InvalidApprovalTokenError(ApprovalError):
    """The token could not be parsed or its HMAC signature did not verify.

    Includes tampered payloads, wrong key id, malformed base64 -- any
    condition where we cannot trust the token's origin.
    """

    reason_code = "invalid_approval_token"


class ExpiredApprovalTokenError(ApprovalError):
    """The token is well-formed and signed but its ``exp`` is in the past.

    Distinguished from ``InvalidApprovalTokenError`` because operators
    care: a wave of expired tokens usually means clock skew or a
    channel latency incident, not tampering.
    """

    reason_code = "approval_token_expired"


class ReplayedApprovalTokenError(ApprovalError):
    """The token verified but its nonce has already been consumed.

    Approval tokens are single-use; the runtime worker consumes the
    nonce as part of resuming a suspended run. A replay attempt means
    either a duplicate delivery (benign) or an attacker replaying a
    captured grant (hostile). Both are terminal.
    """

    reason_code = "approval_token_replayed"


# ---------------------------------------------------------------------------
# Store / channel errors
# ---------------------------------------------------------------------------


class ApprovalNotFoundError(ApprovalError):
    """The approval id does not exist in the store."""

    reason_code = "approval_not_found"


class ApprovalAlreadyDecidedError(ApprovalError):
    """A decision has already been recorded for this approval.

    Emitted when a second grant/deny arrives for the same id. The
    service returns 409; the worker treats it as benign (the run is
    already resuming).
    """

    reason_code = "approval_already_decided"


class ApprovalChannelError(ApprovalError):
    """The approval channel (Teams / Slack / stdout) could not deliver.

    Retryable: the service will fall back to the next configured
    channel; if none succeed the approval is marked ``channel_failed``
    and the run terminates with a policy denial so we never silently
    execute a privileged action.
    """

    reason_code = "approval_channel_failed"


__all__ = [
    "ApprovalAlreadyDecidedError",
    "ApprovalChannelError",
    "ApprovalError",
    "ApprovalNotFoundError",
    "ExpiredApprovalTokenError",
    "InvalidApprovalTokenError",
    "ReplayedApprovalTokenError",
]

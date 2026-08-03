"""Data models for the approval plane.

Three record types cover the full lifecycle:

* :class:`ApprovalRequest` -- pending state written by the approvals
  service when a ``Gate.HUMAN`` / ``Gate.JIT`` run first arrives. It
  captures who is asking, what they are asking to do, and the SoD tags
  the policy plane evaluated so an approver has enough context to
  decide without opening five other consoles.
* :class:`ApprovalDecision` -- terminal state after a human clicks the
  Adaptive Card button (or an equivalent Slack action / CLI dry-run
  grant in a dev cluster). Carries the approver identity, the outcome,
  and a free-text ``reason`` we surface in audit rows.
* :class:`ApprovalToken` -- the *bearer* payload the service hands the
  runtime worker via the ``approval.granted`` event. HMAC-signed by
  :mod:`cf_approvals.tokens` -- **never** construct one directly; go
  through :func:`cf_approvals.tokens.mint_token`.

All three inherit :class:`cf_core.CFModel` (``extra='forbid'``,
``frozen=True``). Extra fields will fail parse loudly so a rogue
producer cannot smuggle a ``dry_run=False`` flag past a validator.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from cf_core._base import CFModel
from pydantic import Field


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class ApprovalOutcome(StrEnum):
    """Terminal decision an approver can record.

    ``TIMED_OUT`` is set by the service when no decision arrives before
    the request's ``expires_at``. The runtime treats it as a deny so we
    never execute a privileged action just because the human went to
    lunch.
    """

    GRANTED = "granted"
    DENIED = "denied"
    TIMED_OUT = "timed_out"


class ApprovalStatus(StrEnum):
    """Lifecycle state of an :class:`ApprovalRequest`.

    Distinct from :class:`ApprovalOutcome` because a request lives in
    ``pending`` while the card is on someone's screen, and moves to
    ``channel_failed`` if every configured channel refused delivery.
    """

    PENDING = "pending"
    DECIDED = "decided"
    CHANNEL_FAILED = "channel_failed"


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


class ApprovalRequest(CFModel):
    """A pending approval, addressable by ``request_id``.

    The service persists this row before publishing the Adaptive Card
    so a channel timeout cannot orphan the run: if publication fails
    the request still exists and the timeout sweeper will mark it
    ``TIMED_OUT`` (which the runtime handles as a deny).
    """

    request_id: str = Field(
        ...,
        min_length=1,
        description="Stable, URL-safe id assigned by the service.",
    )
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(
        ...,
        min_length=1,
        description="Id of the suspended run this approval unblocks.",
    )
    connector: str = Field(..., min_length=1)
    capability: str = Field(
        ...,
        min_length=1,
        description="Fully-qualified capability id, e.g. 'salesforce.orders.write'.",
    )
    gate: str = Field(
        ...,
        min_length=1,
        description=(
            "`human` or `jit` -- the ``Gate`` value that caused this "
            "approval to be required. Kept as a plain string so this "
            "module has no reverse dependency on runtime enums."
        ),
    )
    requester_subject: str = Field(
        ...,
        min_length=1,
        description="Subject that initiated the run (from the verified principal).",
    )
    sod_tags_evaluated: tuple[str, ...] = Field(
        default=(),
        description=(
            "Sensitivity-of-duty tags the policy plane evaluated. Shown "
            "verbatim on the Adaptive Card so the approver sees the "
            "same context the policy engine saw."
        ),
    )
    payload_digest: str = Field(
        ...,
        min_length=1,
        description=(
            "Hex sha256 of the canonicalised run input. Included in the "
            "signed token so a resumed run cannot smuggle a different "
            "payload past the approver."
        ),
    )
    created_at: datetime
    expires_at: datetime = Field(
        ...,
        description=(
            "Absolute wall-clock deadline. If no decision arrives by "
            "this time the sweeper marks the request ``TIMED_OUT``."
        ),
    )
    status: ApprovalStatus = ApprovalStatus.PENDING
    # Free-form JSON the requester attaches for humans; NOT part of the
    # signed token, so it cannot influence the runtime's behaviour.
    context: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecision(CFModel):
    """The recorded outcome of an :class:`ApprovalRequest`."""

    request_id: str = Field(..., min_length=1)
    outcome: ApprovalOutcome
    approver_subject: str | None = Field(
        default=None,
        description=(
            "Subject that clicked the button. ``None`` iff "
            "``outcome == TIMED_OUT`` (no human involved)."
        ),
    )
    decided_at: datetime
    reason: str | None = Field(
        default=None,
        max_length=2048,
        description="Optional free-text justification captured from the card.",
    )


class ApprovalToken(CFModel):
    """Signed payload the runtime worker consumes to resume a run.

    This is *only* the claim set -- the wire form produced by
    :func:`cf_approvals.tokens.mint_token` is a compact
    ``base64url(payload).base64url(signature)`` string. Verifying that
    wire form yields exactly this object.

    ``payload_digest`` mirrors :attr:`ApprovalRequest.payload_digest`;
    the worker re-hashes the resumed request payload and refuses to
    execute if it differs.
    """

    request_id: str = Field(..., min_length=1)
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    gate: str = Field(..., min_length=1)
    approver_subject: str = Field(..., min_length=1)
    payload_digest: str = Field(..., min_length=1)
    # Single-use nonce. The worker consumes the (request_id, nonce)
    # pair once and refuses replays; see
    # :class:`cf_approvals.errors.ReplayedApprovalTokenError`.
    nonce: str = Field(..., min_length=16)
    issued_at: datetime
    expires_at: datetime


__all__ = [
    "ApprovalDecision",
    "ApprovalOutcome",
    "ApprovalRequest",
    "ApprovalStatus",
    "ApprovalToken",
]

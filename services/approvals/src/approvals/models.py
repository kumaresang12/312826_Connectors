"""HTTP request/response bodies for the approvals service.

Split from :mod:`cf_approvals.models` deliberately: those are the
shared cross-service records (persisted, event-bus-serialised); these
are the HTTP wire shapes. Isolating them here means a breaking API
change never has to churn the store schema and vice versa.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from cf_approvals import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)
from pydantic import BaseModel, Field


class ApprovalState(StrEnum):
    """The flattened, display-facing state of an approval request.

    Deliberately a *different* type from :class:`ApprovalStatus` (lifecycle)
    and :class:`ApprovalOutcome` (verdict): it is the union of the parts of
    each that a reader cares about, and naming it separately stops the two
    from being confused for one another again.

    ``PENDING`` is the only actionable value; everything else is terminal.
    """

    PENDING = "pending"
    GRANTED = "granted"
    DENIED = "denied"
    TIMED_OUT = "timed_out"
    CHANNEL_FAILED = "channel_failed"
    #: Decided, but the decision row is missing — should not happen, and is
    #: reported rather than papered over so it cannot masquerade as pending.
    DECIDED = "decided"


def effective_state(status: ApprovalStatus, decision: ApprovalDecision | None) -> ApprovalState:
    """Flatten (lifecycle status, decision) into one display state.

    Note what this does *not* do: infer a timeout from ``expires_at``. An
    elapsed deadline on a still-``pending`` row means the sweeper has not run
    yet, and the decision endpoint would still accept a verdict for it — so
    calling it ``timed_out`` here would contradict what the write side does.
    Readers that want to flag a stale request compare ``expires_at`` themselves.
    """

    if status is ApprovalStatus.DECIDED:
        if decision is None:
            return ApprovalState.DECIDED
        return ApprovalState(decision.outcome.value)
    if status is ApprovalStatus.CHANNEL_FAILED:
        return ApprovalState.CHANNEL_FAILED
    return ApprovalState.PENDING


class CreateApprovalBody(BaseModel):
    """``POST /v1/approvals`` request.

    ``ttl_seconds`` is optional -- absent falls back to
    ``Settings.default_ttl_seconds``. ``payload_digest`` is the hex
    sha256 the caller computed over the canonicalised run input; the
    worker re-hashes on resume and refuses execution on mismatch, so
    a wrong digest here silently makes the approval useless (by design).
    """

    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    gate: str = Field(..., min_length=1, pattern=r"^(human|jit)$")
    requester_subject: str = Field(..., min_length=1)
    sod_tags_evaluated: tuple[str, ...] = Field(default=())
    payload_digest: str = Field(..., min_length=1)
    ttl_seconds: int | None = Field(default=None, ge=30, le=24 * 3600)
    context: dict[str, Any] = Field(default_factory=dict)


class ApprovalView(BaseModel):
    """Read-side view of an :class:`ApprovalRequest`.

    Carries two different vocabularies on purpose, because a reader needs both
    and they answer different questions:

    ``status``
        The request's *lifecycle*: ``pending``, ``decided``, or
        ``channel_failed``. This is the stored column, and the only thing that
        governs whether ``POST /decision`` will be accepted.
    ``state``
        What actually *happened*, flattened for display: ``pending``,
        ``granted``, ``denied``, ``timed_out``, ``channel_failed``.

    The distinction is not academic. ``status`` alone cannot tell a grant from
    a deny — both are ``decided``, and the outcome lives in a separate
    ``approval_decisions`` row — so a reader given only ``status`` either shows
    every settled approval identically or, worse, mistakes the unfamiliar
    ``decided`` for something actionable and offers an Approve button that the
    decision endpoint then refuses with "already decided". ``state`` exists so
    that is not the reader's problem to solve.
    """

    request_id: str
    tenant: str
    run_id: str
    connector: str
    capability: str
    gate: str
    requester_subject: str
    sod_tags_evaluated: tuple[str, ...]
    payload_digest: str
    created_at: datetime
    expires_at: datetime
    status: ApprovalStatus
    context: dict[str, Any]

    #: Effective state for display. Only ``pending`` is actionable.
    state: ApprovalState
    #: The recorded outcome, absent while pending.
    outcome: ApprovalOutcome | None = None
    #: Who decided, and when. ``None`` for a sweeper-recorded timeout (nobody
    #: decided it) as well as while pending.
    approver_subject: str | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None

    @classmethod
    def from_model(
        cls, req: ApprovalRequest, decision: ApprovalDecision | None = None
    ) -> ApprovalView:
        """Project a request, joined with its decision when one exists.

        ``decision`` is optional so callers holding a freshly-created (and
        therefore undecidable) request need not look one up.
        """

        return cls(
            request_id=req.request_id,
            tenant=req.tenant,
            run_id=req.run_id,
            connector=req.connector,
            capability=req.capability,
            gate=req.gate,
            requester_subject=req.requester_subject,
            sod_tags_evaluated=req.sod_tags_evaluated,
            payload_digest=req.payload_digest,
            created_at=req.created_at,
            expires_at=req.expires_at,
            status=req.status,
            context=req.context,
            state=effective_state(req.status, decision),
            outcome=decision.outcome if decision else None,
            approver_subject=decision.approver_subject if decision else None,
            decided_at=decision.decided_at if decision else None,
            decision_reason=decision.reason if decision else None,
        )


class ApprovalCreated(ApprovalView):
    """Create response.

    Adds the channel each configured adapter reported. **Never**
    carries the signed token: the token flows only on the bus event
    so a compromised HTTP client cannot mint or replay a grant.
    """

    delivered_channels: tuple[str, ...] = ()
    failed_channels: tuple[str, ...] = ()


class DecisionBody(BaseModel):
    """``POST /v1/approvals/{id}/decision`` request."""

    outcome: ApprovalOutcome = Field(
        ...,
        description=(
            "Only 'granted' or 'denied' are accepted on the HTTP surface;"
            " 'timed_out' is produced by the sweeper, not by users."
        ),
    )
    approver_subject: str = Field(..., min_length=1)
    reason: str | None = Field(default=None, max_length=2048)


class DecisionView(BaseModel):
    """Read-side view of an :class:`ApprovalDecision`."""

    request_id: str
    outcome: ApprovalOutcome
    approver_subject: str | None
    decided_at: datetime
    reason: str | None


class HealthResponse(BaseModel):
    store: str
    channels: tuple[str, ...]
    #: ``dev`` (decisions unauthenticated) or ``keycloak`` (bearer token
    #: required). Reported so a permissive deployment is visible rather than
    #: inferred from the absence of a 401.
    auth_mode: str = "dev"


class SweepResponse(BaseModel):
    swept: int


__all__ = [
    "ApprovalCreated",
    "ApprovalState",
    "ApprovalView",
    "CreateApprovalBody",
    "DecisionBody",
    "DecisionView",
    "HealthResponse",
    "SweepResponse",
    "effective_state",
]

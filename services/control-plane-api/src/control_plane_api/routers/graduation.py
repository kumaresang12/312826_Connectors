"""Graduation router — propose / apply / reject wave graduations (Phase 14).

The router is intentionally small:

- ``POST /v1/graduation/propose`` — a package maintainer submits a
  freshly-cut :class:`WaveScorecard` and asks the platform to grade
  it. The state machine writes a ``PROPOSED`` record and returns
  the pre-computed :class:`DecisionOutcome` (from
  :func:`decide_graduation`). Callers use the outcome to decide
  whether to move on to ``/apply``; the record is durable regardless.
- ``POST /v1/graduation/{id}/apply`` — approve the proposal (or
  auto-reject if the platform's gates already said no). Writes an
  ``AuditRecord`` with the scorecard hash, reviewer, and ring.
- ``POST /v1/graduation/{id}/reject`` — reject the proposal with an
  operator-supplied reason. Also writes an audit record.
- ``GET /v1/graduation/{package}/{capability}/latest`` — read the
  highest-wave approved record for a (package, capability). The
  wheel gate calls this on every publish.

The router is defence-in-depth: the wheel gate performs its own
scorecard check on the same store, so a malformed / stale record
still cannot smuggle a capability past its wave.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any

from cf_core import Wave
from cf_eval import WaveScorecard
from cf_telemetry.metrics import GRADUATION_APPLY_LATENCY, GRADUATION_STATE
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api import audit
from control_plane_api.deps import GraduationStoreDep, IdentityDep
from control_plane_api.graduation import (
    DecisionOutcome,
    GraduationRecord,
    GraduationState,
    InvalidTransitionError,
    decide_graduation,
    scorecard_key,
)
from control_plane_api.http_errors import CONFLICT, NOT_FOUND, merge

router = APIRouter(prefix="/v1/graduation", tags=["graduation"])


# ---------------------------------------------------------------------------
# HTTP schemas
# ---------------------------------------------------------------------------


class GraduationProposal(BaseModel):
    """Payload for ``POST /v1/graduation/propose``."""

    model_config = ConfigDict(extra="forbid")

    scorecard: WaveScorecard
    proposed_wave: Wave
    blast_radius_review_uri: str | None = None
    ring: str | None = None
    opa_verdict: bool | None = Field(
        default=True,
        # Reject `0` / `1` / `"true"` etc. so contract-fuzzers cannot
        # smuggle a wrong-typed value past the router.
        strict=True,
        description=(
            "Result the caller already got from POST /v1/policy/evaluate for "
            "cf.wave. When None the OPA gate is skipped (dev only)."
        ),
    )
    opa_reasons: list[str] = Field(default_factory=list)


class GraduationDecisionRequest(BaseModel):
    """Payload for ``POST /v1/graduation/{id}/apply|reject``."""

    model_config = ConfigDict(extra="forbid")

    reasons: list[str] = Field(default_factory=list)


class GraduationRecordOut(BaseModel):
    """Wire representation of a :class:`GraduationRecord`."""

    model_config = ConfigDict(extra="forbid")

    id: str
    package: str
    capability: str
    version: str
    target_wave: Wave
    state: GraduationState
    scorecard_hash: str
    reviewer: str | None = None
    blast_radius_review_uri: str | None = None
    ring: str | None = None
    reasons: list[str] = Field(default_factory=list)
    proposed_at: str
    decided_at: str | None = None

    @classmethod
    def from_record(cls, r: GraduationRecord) -> GraduationRecordOut:
        return cls(
            id=r.id,
            package=r.package,
            capability=r.capability,
            version=r.version,
            target_wave=r.target_wave,
            state=r.state,
            scorecard_hash=r.scorecard_hash,
            reviewer=r.reviewer,
            blast_radius_review_uri=r.blast_radius_review_uri,
            ring=r.ring,
            reasons=list(r.reasons),
            proposed_at=r.proposed_at.isoformat(),
            decided_at=r.decided_at.isoformat() if r.decided_at else None,
        )


class GraduationProposalResult(BaseModel):
    """Response body for ``POST /v1/graduation/propose``.

    Combines the persisted record with the platform's pre-computed
    verdict, so a caller sees in one round-trip whether the proposal
    will succeed if they hit ``/apply``.
    """

    model_config = ConfigDict(extra="forbid")

    record: GraduationRecordOut
    verdict: DecisionOutcome


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/propose",
    status_code=status.HTTP_201_CREATED,
    response_model=GraduationProposalResult,
)
async def propose(
    body: GraduationProposal,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationProposalResult:
    """Register a new graduation proposal and pre-compute the verdict.

    The record is persisted in ``PROPOSED`` state regardless of the
    verdict; that keeps the audit trail complete (an operator can see
    every attempted graduation, not just the successful ones).
    """
    verdict = decide_graduation(
        scorecard=body.scorecard,
        proposed_wave=body.proposed_wave,
        blast_radius_review_uri=body.blast_radius_review_uri,
        opa_verdict=body.opa_verdict,
        opa_reasons=tuple(body.opa_reasons),
    )
    record = GraduationRecord(
        package=body.scorecard.package,
        capability=body.scorecard.capability,
        version=body.scorecard.version,
        target_wave=body.proposed_wave,
        scorecard_hash=scorecard_key(body.scorecard),
        blast_radius_review_uri=body.blast_radius_review_uri,
        ring=body.ring,
        reasons=verdict.reasons,
    )
    stored = await store.propose(record)

    await audit.write_audit(
        request,
        actor=actor,
        action="graduation.proposed",
        resource_type="graduation",
        resource_id=stored.id,
        detail={
            "package": stored.package,
            "capability": stored.capability,
            "version": stored.version,
            "target_wave": stored.target_wave.value,
            "scorecard_hash": stored.scorecard_hash,
            "ring": stored.ring,
            "auto_verdict_approved": verdict.approved,
            "auto_verdict_reasons": list(verdict.reasons),
        },
    )

    return GraduationProposalResult(
        record=GraduationRecordOut.from_record(stored),
        verdict=verdict,
    )


@router.post(
    "/{graduation_id}/apply",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND, CONFLICT),
)
async def apply_(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    """Approve a proposal.

    The caller has confirmed the proposal's pre-computed verdict
    was ``approved=True``. If the platform's gates say otherwise
    the caller should use ``/reject`` instead; this endpoint refuses
    to approve a record whose stored reasons are non-empty, so an
    operator can't override a failing scorecard by accident.
    """
    existing = await store.get(graduation_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"graduation {graduation_id!r} not found",
        )
    if existing.reasons:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "cannot approve a graduation whose gates failed",
                "reasons": list(existing.reasons),
            },
        )
    t0 = perf_counter()
    outcome_label = "error"
    try:
        try:
            updated = await store.apply_decision(
                graduation_id,
                state=GraduationState.APPROVED,
                reviewer=actor,
                reasons=tuple(body.reasons),
            )
        except InvalidTransitionError as e:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(e)
            ) from e

        await audit.write_audit(
            request,
            actor=actor,
            action="graduation.applied",
            resource_type="graduation",
            resource_id=updated.id,
            detail=_audit_detail(updated),
        )
        GRADUATION_STATE.labels(
            service="control-plane-api",
            state=updated.state.value,
            wave=updated.target_wave.value,
        ).inc()
        outcome_label = "approved"
        return GraduationRecordOut.from_record(updated)
    finally:
        GRADUATION_APPLY_LATENCY.labels(
            service="control-plane-api", outcome=outcome_label
        ).observe(perf_counter() - t0)


@router.post(
    "/{graduation_id}/rollback",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND, CONFLICT),
)
async def rollback(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    """Reverse a previously-APPROVED graduation.

    Only APPROVED records can be rolled back (Phase C). The
    state machine transitions ``APPROVED -> ROLLED_BACK`` and
    ``latest_approved`` stops returning this record, so the wheel
    gate immediately treats the capability as "not graduated for
    ``target_wave``" -- new publishes at that wave fail closed.

    Rollback reasons are required (an empty ``reasons`` list is
    accepted by Pydantic but strongly discouraged; the audit row
    captures whatever the caller supplies).
    """
    existing = await store.get(graduation_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"graduation {graduation_id!r} not found",
        )
    t0 = perf_counter()
    outcome_label = "error"
    try:
        try:
            updated = await store.apply_decision(
                graduation_id,
                state=GraduationState.ROLLED_BACK,
                reviewer=actor,
                reasons=tuple(body.reasons),
            )
        except InvalidTransitionError as e:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(e)
            ) from e

        await audit.write_audit(
            request,
            actor=actor,
            action="graduation.rolled_back",
            resource_type="graduation",
            resource_id=updated.id,
            detail=_audit_detail(updated),
        )
        GRADUATION_STATE.labels(
            service="control-plane-api",
            state=updated.state.value,
            wave=updated.target_wave.value,
        ).inc()
        outcome_label = "rolled_back"
        return GraduationRecordOut.from_record(updated)
    finally:
        GRADUATION_APPLY_LATENCY.labels(
            service="control-plane-api", outcome=outcome_label
        ).observe(perf_counter() - t0)


@router.post(
    "/{graduation_id}/reject",
    response_model=GraduationRecordOut,
    responses=merge(NOT_FOUND, CONFLICT),
)
async def reject(
    graduation_id: str,
    body: GraduationDecisionRequest,
    store: GraduationStoreDep,
    actor: IdentityDep,
    request: Request,
) -> GraduationRecordOut:
    """Reject a proposal with operator-supplied reasons.

    Reasons are appended to whatever the platform's gates already
    logged, so an audit reader sees both the automatic verdict and
    the human justification.
    """
    existing = await store.get(graduation_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"graduation {graduation_id!r} not found",
        )
    combined = tuple(existing.reasons) + tuple(body.reasons)
    t0 = perf_counter()
    outcome_label = "error"
    try:
        try:
            updated = await store.apply_decision(
                graduation_id,
                state=GraduationState.REJECTED,
                reviewer=actor,
                reasons=combined,
            )
        except InvalidTransitionError as e:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(e)
            ) from e

        await audit.write_audit(
            request,
            actor=actor,
            action="graduation.rejected",
            resource_type="graduation",
            resource_id=updated.id,
            detail=_audit_detail(updated),
        )
        GRADUATION_STATE.labels(
            service="control-plane-api",
            state=updated.state.value,
            wave=updated.target_wave.value,
        ).inc()
        outcome_label = "rejected"
        return GraduationRecordOut.from_record(updated)
    finally:
        GRADUATION_APPLY_LATENCY.labels(
            service="control-plane-api", outcome=outcome_label
        ).observe(perf_counter() - t0)


@router.get(
    "/latest/{package}/{capability}",
    response_model=GraduationRecordOut | None,
)
async def latest(
    package: str,
    capability: str,
    store: GraduationStoreDep,
) -> GraduationRecordOut | None:
    """Return the highest-wave approved record for ``(package, capability)``.

    The wheel gate calls this on every publish; it is safe to expose
    read-only to any authenticated caller. Namespaced under
    ``/latest/`` so it never collides with reserved sub-paths
    (``/propose``, ``/{id}/apply``, etc.).
    """
    rec = await store.latest_approved(package, capability)
    return GraduationRecordOut.from_record(rec) if rec else None


@router.get(
    "/by-package/{package}",
    response_model=list[GraduationRecordOut],
)
async def list_for_package(
    package: str,
    store: GraduationStoreDep,
) -> list[GraduationRecordOut]:
    """List every graduation record for ``package``.

    Namespaced under ``/by-package/`` so it does not collide with the
    reserved sub-paths (``/propose``, ``/{id}/apply``, etc.) when a
    package name happens to match one of them.
    """
    records = await store.list_for(package)
    return [GraduationRecordOut.from_record(r) for r in records]


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _audit_detail(rec: GraduationRecord) -> dict[str, Any]:
    """Common audit payload for apply/reject."""
    return {
        "package": rec.package,
        "capability": rec.capability,
        "version": rec.version,
        "target_wave": rec.target_wave.value,
        "state": rec.state.value,
        "scorecard_hash": rec.scorecard_hash,
        "blast_radius_review_uri": rec.blast_radius_review_uri,
        "ring": rec.ring,
        "reasons": list(rec.reasons),
    }
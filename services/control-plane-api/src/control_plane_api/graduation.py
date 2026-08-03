"""Wave-graduation state machine (Phase 14).

A **graduation** is a control-plane record that promotes one
capability (identified by ``(package, capability, version)``) from
one wave to the next. The state machine is intentionally boring:

- ``PROPOSED``: a scorecard has been submitted; the platform has
  neither accepted nor rejected it yet.
- ``APPROVED``: the scorecard cleared its ladder rung, a
  blast-radius review is attached, and OPA ``wave.rego`` accepted
  the transition. From here on the capability publishes at this
  wave (:mod:`control_plane_api.wheel` consults the store).
- ``REJECTED``: any one of the three gates failed. The reason is
  recorded verbatim in :attr:`GraduationRecord.reasons` and in
  the ``AuditRecord`` written at rejection time.
- ``ROLLED_BACK``: a previously-APPROVED graduation has been
  rolled back. From this state the capability is no longer
  considered graduated for its ``target_wave``; the wheel gate
  treats it the same as REJECTED (see ``latest_approved`` below,
  which already filters on APPROVED only).

The store below is deliberately in-memory. The scorecard payload
already lives in a durable artefact store (its hash is the audit
key); persisting graduation *records* to Postgres is a Phase 15
concern (SRE hardening), not an exit-criterion for Phase 14.
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from cf_core import ConnectorPackage, Wave
from cf_eval import (
    WaveScorecard,
    meets_threshold,
    scorecard_hash,
)
from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


class GraduationState(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    # Phase C: a previously-APPROVED graduation can be rolled back.
    # From this state the capability is no longer considered
    # graduated for its ``target_wave``; the wheel gate treats it
    # the same as REJECTED (see ``latest_approved`` below, which
    # already filters on APPROVED only).
    ROLLED_BACK = "rolled_back"


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(UTC)


class GraduationRecord(BaseModel):
    """One graduation proposal + verdict.

    The record is the platform's answer to "at what wave may this
    (package, capability, version) be run today?". :meth:`is_terminal`
    is True once the state machine has decided; wheel-gate lookups
    filter for approved records only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=_uuid)
    package: str
    capability: str
    version: str
    target_wave: Wave
    state: GraduationState = GraduationState.PROPOSED
    scorecard_hash: str = Field(
        ...,
        description="sha256(scorecard) at proposal time — pins the decision to a specific harness run.",
    )
    reviewer: str | None = Field(
        default=None,
        description="Principal who approved/rejected. None while PROPOSED.",
    )
    blast_radius_review_uri: str | None = Field(
        default=None,
        description="URI of the documented blast-radius review artefact (required for approval).",
    )
    ring: str | None = Field(
        default=None,
        description="Rollout ring the approval applies to (canary/early/broad); None for W1 & FOUNDATION.",
    )
    reasons: tuple[str, ...] = Field(
        default=(),
        description="Human-readable reasons, populated on REJECTED and on scorecard-ladder failure.",
    )
    proposed_at: datetime = Field(default_factory=_now)
    decided_at: datetime | None = None

    def is_terminal(self) -> bool:
        # ROLLED_BACK is terminal for lifecycle purposes; the wheel
        # gate treats it as "not approved" via ``latest_approved``.
        return self.state in (
            GraduationState.APPROVED,
            GraduationState.REJECTED,
            GraduationState.ROLLED_BACK,
        )


# ---------------------------------------------------------------------------
# Store protocol + in-memory implementation
# ---------------------------------------------------------------------------


class GraduationStore(Protocol):
    async def propose(self, record: GraduationRecord) -> GraduationRecord: ...
    async def apply_decision(
        self,
        graduation_id: str,
        *,
        state: GraduationState,
        reviewer: str,
        reasons: tuple[str, ...] = (),
    ) -> GraduationRecord: ...
    async def get(self, graduation_id: str) -> GraduationRecord | None: ...
    async def latest_approved(
        self, package: str, capability: str
    ) -> GraduationRecord | None: ...
    async def list_for(
        self, package: str, capability: str | None = None
    ) -> list[GraduationRecord]: ...


class GraduationError(Exception):
    """Base for graduation-related failures."""


class InvalidTransitionError(GraduationError):
    """Attempted to move a terminal record or an unknown id."""


class InMemoryGraduationStore:
    """In-process graduation store. Thread-safe under asyncio."""

    def __init__(self) -> None:
        self._by_id: dict[str, GraduationRecord] = {}
        self._lock = Lock()

    async def propose(self, record: GraduationRecord) -> GraduationRecord:
        async with self._lock:
            if record.id in self._by_id:
                raise GraduationError(f"graduation {record.id!r} already exists")
            self._by_id[record.id] = record
            return record

    async def apply_decision(
        self,
        graduation_id: str,
        *,
        state: GraduationState,
        reviewer: str,
        reasons: tuple[str, ...] = (),
    ) -> GraduationRecord:
        if state is GraduationState.PROPOSED:
            raise InvalidTransitionError(
                "apply_decision requires a terminal state (APPROVED, REJECTED, or ROLLED_BACK)"
            )
        async with self._lock:
            existing = self._by_id.get(graduation_id)
            if existing is None:
                raise InvalidTransitionError(f"graduation {graduation_id!r} not found")
            # Rollback is the ONE reversible transition: an APPROVED
            # record may be rolled back. Every other terminal state
            # (REJECTED, ROLLED_BACK) is final. Non-terminal records
            # (PROPOSED) accept any of the three terminal moves.
            if state is GraduationState.ROLLED_BACK:
                if existing.state is not GraduationState.APPROVED:
                    raise InvalidTransitionError(
                        f"only APPROVED graduations can be rolled back; "
                        f"{graduation_id!r} is {existing.state.value}"
                    )
            elif existing.is_terminal():
                raise InvalidTransitionError(
                    f"graduation {graduation_id!r} already {existing.state.value}"
                )
            updated = existing.model_copy(
                update={
                    "state": state,
                    "reviewer": reviewer,
                    "reasons": reasons,
                    "decided_at": _now(),
                }
            )
            self._by_id[graduation_id] = updated
            return updated

    async def get(self, graduation_id: str) -> GraduationRecord | None:
        return self._by_id.get(graduation_id)

    async def latest_approved(
        self, package: str, capability: str
    ) -> GraduationRecord | None:
        # Highest wave among approved records for this (package, capability).
        # If several records approve the same wave, most-recent wins.
        approved = [
            r
            for r in self._by_id.values()
            if r.package == package
            and r.capability == capability
            and r.state is GraduationState.APPROVED
        ]
        if not approved:
            return None
        # Sort by (wave rank, decided_at). Rank uses the same ordering
        # as the wheel gate: FOUNDATION < W1 < W2 < W3.
        rank = {Wave.FOUNDATION: 0, Wave.W1: 1, Wave.W2: 2, Wave.W3: 3}
        approved.sort(
            key=lambda r: (rank[r.target_wave], r.decided_at or r.proposed_at),
        )
        return approved[-1]

    async def list_for(
        self, package: str, capability: str | None = None
    ) -> list[GraduationRecord]:
        results = [
            r
            for r in self._by_id.values()
            if r.package == package
            and (capability is None or r.capability == capability)
        ]
        return sorted(results, key=lambda r: r.proposed_at)


# ---------------------------------------------------------------------------
# State-machine gates
# ---------------------------------------------------------------------------


class DecisionOutcome(BaseModel):
    """Structured verdict returned by :func:`decide_graduation`.

    Encoded as a Pydantic model so it round-trips into HTTP responses
    and audit-log details without additional glue.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    approved: bool
    reasons: tuple[str, ...] = ()


def decide_graduation(
    *,
    scorecard: WaveScorecard,
    proposed_wave: Wave,
    blast_radius_review_uri: str | None,
    opa_verdict: bool | None = True,
    opa_reasons: tuple[str, ...] = (),
) -> DecisionOutcome:
    """Apply the three graduation gates in a fixed order.

    Gates (all must pass):

    1. Scorecard clears the ladder rung for ``proposed_wave``.
    2. A blast-radius review URI is attached (any non-empty string
       counts; the platform does not fetch it — that's a manual step
       auditors follow).
    3. OPA ``wave.rego`` accepted the transition; the caller has
       already asked the policy plane and passes the boolean +
       reason list in ``opa_verdict`` / ``opa_reasons``. When the
       policy plane is unavailable, pass ``None`` to skip this gate;
       tests use this. Production callers must always pass a
       concrete boolean.
    """
    reasons: list[str] = []

    # Gate 1: scorecard vs. ladder.
    verdict = meets_threshold(scorecard, proposed_wave)
    if not verdict.passed:
        reasons.extend(f"scorecard: {r}" for r in verdict.reasons)

    # Gate 2: blast-radius review.
    if proposed_wave in (Wave.W2, Wave.W3):
        if not blast_radius_review_uri or not blast_radius_review_uri.strip():
            reasons.append(
                f"blast_radius_review: required at {proposed_wave.value} but not attached"
            )

    # Gate 3: OPA wave.rego.
    if opa_verdict is False:
        reasons.append("opa.wave: transition denied")
        reasons.extend(f"opa.wave: {r}" for r in opa_reasons)

    return DecisionOutcome(approved=not reasons, reasons=tuple(reasons))


def scorecard_supports(
    scorecard: WaveScorecard,
    *,
    package: str,
    capability: str,
    version: str,
    at_wave: Wave,
) -> DecisionOutcome:
    """Wheel-gate helper: does ``scorecard`` justify publishing at ``at_wave``?

    Rules:

    1. The scorecard must be *for* the correct (package, capability,
       version). A scorecard cut for v1.2.3 is not automatically
       valid for v1.2.4 — the harness must be re-run.
    2. The scorecard's target wave must be >= ``at_wave`` (a W3
       scorecard is sufficient to publish at W1 or W2).
    3. The scorecard must clear the ladder for ``at_wave``.

    :func:`cf_eval.scorecard_hash` is not checked here; the caller
    is expected to bind a specific hash separately (typically via
    the graduation record it looked up).
    """
    reasons: list[str] = []
    if scorecard.package != package:
        reasons.append(
            f"scorecard.package={scorecard.package!r} but publishing {package!r}"
        )
    if scorecard.capability != capability:
        reasons.append(
            f"scorecard.capability={scorecard.capability!r} but publishing {capability!r}"
        )
    if scorecard.version != version:
        reasons.append(
            f"scorecard.version={scorecard.version!r} but publishing {version!r}"
        )

    rank = {Wave.FOUNDATION: 0, Wave.W1: 1, Wave.W2: 2, Wave.W3: 3}
    if rank[scorecard.target_wave] < rank[at_wave]:
        reasons.append(
            f"scorecard covers {scorecard.target_wave.value!r} which is below {at_wave.value!r}"
        )

    verdict = meets_threshold(scorecard, at_wave)
    if not verdict.passed:
        reasons.extend(f"ladder: {r}" for r in verdict.reasons)

    return DecisionOutcome(approved=not reasons, reasons=tuple(reasons))


def scorecard_key(scorecard: WaveScorecard) -> str:
    """Return the deterministic audit key for ``scorecard`` (delegate to cf_eval)."""
    return scorecard_hash(scorecard)


class ManifestScorecardMismatchError(GraduationError):
    """Raised by the wheel gate when the graduation-store state cannot support a manifest."""


async def assert_manifest_matches_graduations(
    manifest: ConnectorPackage,
    store: GraduationStore,
) -> None:
    """Refuse a manifest whose capability waves outrun their scorecards.

    For every capability declared in ``manifest``:

    - FOUNDATION-target capabilities are always allowed (no scorecard needed).
    - Any higher wave (W1/W2/W3) requires an approved graduation record
      for ``(manifest.name, capability.name)`` whose ``target_wave`` is
      at least the capability's target.

    Raises :class:`ManifestScorecardMismatchError` on the first failure
    so the caller can surface a clear, actionable message.
    """
    rank = {Wave.FOUNDATION: 0, Wave.W1: 1, Wave.W2: 2, Wave.W3: 3}
    for cap in manifest.capabilities:
        target = cap.wave_target or Wave.FOUNDATION
        if rank[target] == 0:
            # FOUNDATION: not part of the eval-harness contract.
            continue
        approved = await store.latest_approved(manifest.name, cap.name)
        if approved is None:
            raise ManifestScorecardMismatchError(
                f"capability {cap.name!r} targets wave {target.value!r} but no "
                f"approved graduation exists for it; run the eval-harness and "
                f"submit a scorecard via POST /v1/graduation/propose first."
            )
        if rank[approved.target_wave] < rank[target]:
            raise ManifestScorecardMismatchError(
                f"capability {cap.name!r} targets wave {target.value!r} but the "
                f"highest approved graduation is only "
                f"{approved.target_wave.value!r}; run the eval-harness at the "
                f"higher wave and get it approved before publishing."
            )


__all__ = (
    "DecisionOutcome",
    "GraduationError",
    "GraduationRecord",
    "GraduationState",
    "GraduationStore",
    "InMemoryGraduationStore",
    "InvalidTransitionError",
    "ManifestScorecardMismatchError",
    "assert_manifest_matches_graduations",
    "decide_graduation",
    "scorecard_key",
    "scorecard_supports",
)
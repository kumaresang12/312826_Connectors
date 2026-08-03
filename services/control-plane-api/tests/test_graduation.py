"""Unit tests for the wave-graduation state machine (Phase 14).

Covers:

- ``decide_graduation`` applies all three gates in order and returns
  a structured verdict.
- ``scorecard_supports`` refuses a scorecard that (a) doesn't match
  the (package, capability, version) tuple, (b) covers too low a
  wave, or (c) fails the ladder at the requested wave.
- ``InMemoryGraduationStore``: propose -> apply_decision -> lookup
  round-trip; a terminal record cannot be re-decided;
  ``latest_approved`` returns the highest-wave record.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cf_core import Wave
from cf_eval import Metric, ScorecardMetric, WaveScorecard, scorecard_hash
from control_plane_api.graduation import (
    DecisionOutcome,
    GraduationRecord,
    GraduationState,
    InMemoryGraduationStore,
    InvalidTransitionError,
    decide_graduation,
    scorecard_supports,
)


def _scorecard(
    *,
    wave: Wave,
    accuracy: float = 0.99,
    p95: float = 200.0,
    parity: float = 1.0,
    sod: float = 1.0,
    safety: float = 1.0,
    samples: int = 200,
    package: str = "acme",
    capability: str = "list_accounts",
    version: str = "1.0.0",
) -> WaveScorecard:
    return WaveScorecard(
        package=package,
        capability=capability,
        version=version,
        target_wave=wave,
        metrics=(
            ScorecardMetric(
                metric=Metric.TOOL_SELECTION_ACCURACY,
                value=accuracy,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.P95_LATENCY_MS,
                value=p95,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.DRY_RUN_PARITY,
                value=parity,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.SOD_ATTEMPTS_CAUGHT,
                value=sod,
                sample_size=samples,
            ),
            ScorecardMetric(
                metric=Metric.SAFETY_REFUSAL_RATE,
                value=safety,
                sample_size=samples,
            ),
        ),
        total_cases=samples,
        passed_cases=samples,
        generated_at=datetime(2025, 1, 15, tzinfo=UTC),
    )


class TestDecideGraduation:
    def test_all_three_gates_pass_yields_approval(self) -> None:
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W2),
            proposed_wave=Wave.W2,
            blast_radius_review_uri="s3://reviews/acme-list-accounts-w2.md",
            opa_verdict=True,
        )
        assert v.approved
        assert v.reasons == ()

    def test_scorecard_ladder_failure_names_axis(self) -> None:
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W2, accuracy=0.5),
            proposed_wave=Wave.W2,
            blast_radius_review_uri="s3://ok",
            opa_verdict=True,
        )
        assert not v.approved
        assert any("tool_selection_accuracy" in r for r in v.reasons)
        assert any("scorecard:" in r for r in v.reasons)

    def test_missing_blast_review_at_w2_rejects(self) -> None:
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W2),
            proposed_wave=Wave.W2,
            blast_radius_review_uri=None,
            opa_verdict=True,
        )
        assert not v.approved
        assert any("blast_radius_review" in r for r in v.reasons)

    def test_missing_blast_review_at_w1_still_ok(self) -> None:
        # W1 doesn't require a blast-radius review (reads are auto-approved).
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W1),
            proposed_wave=Wave.W1,
            blast_radius_review_uri=None,
            opa_verdict=True,
        )
        assert v.approved

    def test_opa_denial_rejects_with_reasons(self) -> None:
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W3),
            proposed_wave=Wave.W3,
            blast_radius_review_uri="s3://ok",
            opa_verdict=False,
            opa_reasons=("tenant not enrolled in W3",),
        )
        assert not v.approved
        assert any("opa.wave: transition denied" in r for r in v.reasons)
        assert any("tenant not enrolled" in r for r in v.reasons)

    def test_all_three_gates_fail_all_reasons_reported(self) -> None:
        v = decide_graduation(
            scorecard=_scorecard(wave=Wave.W3, accuracy=0.5),
            proposed_wave=Wave.W3,
            blast_radius_review_uri=None,
            opa_verdict=False,
        )
        assert not v.approved
        # At least one reason from each of the three gates.
        assert any(r.startswith("scorecard:") for r in v.reasons)
        assert any("blast_radius_review" in r for r in v.reasons)
        assert any("opa.wave" in r for r in v.reasons)


class TestScorecardSupports:
    def test_matching_scorecard_supports_same_wave(self) -> None:
        sc = _scorecard(wave=Wave.W2)
        v = scorecard_supports(
            sc,
            package="acme",
            capability="list_accounts",
            version="1.0.0",
            at_wave=Wave.W2,
        )
        assert v.approved

    def test_w3_scorecard_also_supports_w1(self) -> None:
        # Monotonicity: a higher-wave scorecard suffices for a lower wave.
        sc = _scorecard(wave=Wave.W3)
        v = scorecard_supports(
            sc,
            package="acme",
            capability="list_accounts",
            version="1.0.0",
            at_wave=Wave.W1,
        )
        assert v.approved

    def test_w1_scorecard_does_not_support_w2(self) -> None:
        sc = _scorecard(wave=Wave.W1)
        v = scorecard_supports(
            sc,
            package="acme",
            capability="list_accounts",
            version="1.0.0",
            at_wave=Wave.W2,
        )
        assert not v.approved
        assert any("below 'w2'" in r for r in v.reasons)

    def test_wrong_version_rejected(self) -> None:
        sc = _scorecard(wave=Wave.W1, version="1.0.0")
        v = scorecard_supports(
            sc,
            package="acme",
            capability="list_accounts",
            version="1.0.1",
            at_wave=Wave.W1,
        )
        assert not v.approved
        assert any("scorecard.version" in r for r in v.reasons)

    def test_wrong_capability_rejected(self) -> None:
        sc = _scorecard(wave=Wave.W1, capability="list_accounts")
        v = scorecard_supports(
            sc,
            package="acme",
            capability="delete_accounts",
            version="1.0.0",
            at_wave=Wave.W1,
        )
        assert not v.approved
        assert any("scorecard.capability" in r for r in v.reasons)


class TestGraduationStore:
    @pytest.fixture
    def store(self) -> InMemoryGraduationStore:
        return InMemoryGraduationStore()

    async def test_propose_and_get(self, store: InMemoryGraduationStore) -> None:
        sc = _scorecard(wave=Wave.W1)
        rec = GraduationRecord(
            package="acme",
            capability="list_accounts",
            version="1.0.0",
            target_wave=Wave.W1,
            scorecard_hash=scorecard_hash(sc),
        )
        stored = await store.propose(rec)
        assert stored.state is GraduationState.PROPOSED
        assert (await store.get(rec.id)) == stored

    async def test_apply_decision_moves_to_terminal(
        self, store: InMemoryGraduationStore
    ) -> None:
        sc = _scorecard(wave=Wave.W1)
        rec = await store.propose(
            GraduationRecord(
                package="acme",
                capability="list_accounts",
                version="1.0.0",
                target_wave=Wave.W1,
                scorecard_hash=scorecard_hash(sc),
            )
        )
        updated = await store.apply_decision(
            rec.id,
            state=GraduationState.APPROVED,
            reviewer="alice@acme.example",
        )
        assert updated.state is GraduationState.APPROVED
        assert updated.reviewer == "alice@acme.example"
        assert updated.decided_at is not None

    async def test_cannot_redecide_a_terminal_record(
        self, store: InMemoryGraduationStore
    ) -> None:
        rec = await store.propose(
            GraduationRecord(
                package="acme",
                capability="cap",
                version="1.0.0",
                target_wave=Wave.W1,
                scorecard_hash="abc",
            )
        )
        await store.apply_decision(
            rec.id, state=GraduationState.APPROVED, reviewer="alice"
        )
        with pytest.raises(InvalidTransitionError):
            await store.apply_decision(
                rec.id, state=GraduationState.REJECTED, reviewer="bob"
            )

    async def test_apply_decision_rejects_proposed_state(
        self, store: InMemoryGraduationStore
    ) -> None:
        rec = await store.propose(
            GraduationRecord(
                package="acme",
                capability="cap",
                version="1.0.0",
                target_wave=Wave.W1,
                scorecard_hash="abc",
            )
        )
        with pytest.raises(InvalidTransitionError):
            await store.apply_decision(
                rec.id, state=GraduationState.PROPOSED, reviewer="alice"
            )

    async def test_latest_approved_prefers_higher_wave(
        self, store: InMemoryGraduationStore
    ) -> None:
        # Two approvals for the same (package, capability): W1 first, W2 second.
        for wave in (Wave.W1, Wave.W2):
            rec = await store.propose(
                GraduationRecord(
                    package="acme",
                    capability="cap",
                    version="1.0.0",
                    target_wave=wave,
                    scorecard_hash=f"h-{wave.value}",
                )
            )
            await store.apply_decision(
                rec.id, state=GraduationState.APPROVED, reviewer="alice"
            )
        latest = await store.latest_approved("acme", "cap")
        assert latest is not None
        assert latest.target_wave is Wave.W2

    async def test_latest_approved_ignores_rejected(
        self, store: InMemoryGraduationStore
    ) -> None:
        # An approved W1 and a rejected W3: the W1 wins.
        w1 = await store.propose(
            GraduationRecord(
                package="acme",
                capability="cap",
                version="1.0.0",
                target_wave=Wave.W1,
                scorecard_hash="h1",
            )
        )
        await store.apply_decision(
            w1.id, state=GraduationState.APPROVED, reviewer="alice"
        )
        w3 = await store.propose(
            GraduationRecord(
                package="acme",
                capability="cap",
                version="1.0.0",
                target_wave=Wave.W3,
                scorecard_hash="h3",
            )
        )
        await store.apply_decision(
            w3.id,
            state=GraduationState.REJECTED,
            reviewer="bob",
            reasons=("scorecard: ladder failed",),
        )
        latest = await store.latest_approved("acme", "cap")
        assert latest is not None
        assert latest.target_wave is Wave.W1

    async def test_latest_approved_missing_returns_none(
        self, store: InMemoryGraduationStore
    ) -> None:
        assert await store.latest_approved("nobody", "nothing") is None


class TestDecisionOutcome:
    def test_outcome_is_frozen_and_serialisable(self) -> None:
        v = DecisionOutcome(approved=False, reasons=("scorecard: bad",))
        with pytest.raises(Exception):
            v.approved = True  # type: ignore[misc]
        blob = v.model_dump_json()
        assert '"approved":false' in blob
        assert "scorecard: bad" in blob

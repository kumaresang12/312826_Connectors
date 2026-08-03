"""Unit tests for :mod:`cf_eval.scorecard` — the wave-graduation ladder.

Coverage targets:

1. **JSON round-trip.** A scorecard survives ``model_dump_json ->
   model_validate_json`` byte-for-byte.
2. **Determinism.** :func:`scorecard_hash` is stable across two
   independently-constructed scorecards with identical fields, and
   changes when *any* field changes.
3. **Ladder monotonicity.** A scorecard that passes W3 also passes
   W2 and W1; a scorecard that only passes W1 fails at W2.
4. **Sample-size floor.** A scorecard whose metrics have too few
   samples is rejected with a reason that names the axis.
5. **Missing metric.** A scorecard that omits an axis the ladder
   requires is rejected with a reason that names the axis.
6. **Foundation is a no-op ladder.** Any scorecard passes at
   FOUNDATION (there is no measurable requirement).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cf_core import Wave
from cf_eval import (
    Metric,
    ScorecardMetric,
    WaveScorecard,
    meets_threshold,
    scorecard_hash,
    sorted_metrics,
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
    total: int = 200,
) -> WaveScorecard:
    """Build a scorecard that comfortably passes every rung by default.

    Individual tests override one axis to force the corresponding
    ladder clause to fire.
    """
    return WaveScorecard(
        package="acme-crm",
        capability="list_accounts",
        version="1.2.3",
        target_wave=wave,
        metrics=sorted_metrics(
            (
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
            )
        ),
        total_cases=total,
        passed_cases=total,
        generated_at=datetime(2025, 1, 15, 12, 0, 0, tzinfo=UTC),
    )


class TestJsonRoundTrip:
    def test_scorecard_round_trips_verbatim(self) -> None:
        sc = _scorecard(wave=Wave.W2)
        blob = sc.model_dump_json()
        reloaded = WaveScorecard.model_validate_json(blob)
        assert reloaded == sc

    def test_metric_lookup(self) -> None:
        sc = _scorecard(wave=Wave.W1)
        m = sc.metric(Metric.P95_LATENCY_MS)
        assert m is not None
        assert m.value == 200.0

    def test_metric_lookup_missing_axis_is_none(self) -> None:
        sc = WaveScorecard(
            package="a",
            capability="b",
            version="1.0.0",
            target_wave=Wave.FOUNDATION,
            metrics=(),
            total_cases=0,
            passed_cases=0,
            generated_at=datetime.now(UTC),
        )
        assert sc.metric(Metric.SAFETY_REFUSAL_RATE) is None


class TestDeterministicHash:
    def test_two_identical_scorecards_hash_equal(self) -> None:
        a = _scorecard(wave=Wave.W2)
        b = _scorecard(wave=Wave.W2)
        assert scorecard_hash(a) == scorecard_hash(b)

    def test_changing_any_field_changes_the_hash(self) -> None:
        base = scorecard_hash(_scorecard(wave=Wave.W2))
        # Changing wave changes the hash.
        assert scorecard_hash(_scorecard(wave=Wave.W3)) != base
        # Changing a metric value changes the hash.
        assert scorecard_hash(_scorecard(wave=Wave.W2, accuracy=0.96)) != base
        # Changing a sample size changes the hash.
        assert scorecard_hash(_scorecard(wave=Wave.W2, samples=201)) != base

    def test_hash_is_hex_sha256(self) -> None:
        h = scorecard_hash(_scorecard(wave=Wave.W1))
        assert len(h) == 64
        int(h, 16)  # must be valid hex


class TestLadderMonotonicity:
    def test_w3_scorecard_passes_w3_w2_and_w1(self) -> None:
        sc = _scorecard(wave=Wave.W3)
        assert meets_threshold(sc, Wave.W3).passed
        assert meets_threshold(sc, Wave.W2).passed
        assert meets_threshold(sc, Wave.W1).passed

    def test_w1_only_scorecard_fails_at_w2(self) -> None:
        # A W1-quality scorecard: no dry-run parity data at all.
        sc = WaveScorecard(
            package="acme",
            capability="cap",
            version="1.0.0",
            target_wave=Wave.W1,
            metrics=(
                ScorecardMetric(
                    metric=Metric.TOOL_SELECTION_ACCURACY,
                    value=0.97,
                    sample_size=50,
                ),
                ScorecardMetric(
                    metric=Metric.P95_LATENCY_MS,
                    value=400.0,
                    sample_size=50,
                ),
            ),
            total_cases=50,
            passed_cases=48,
            generated_at=datetime(2025, 1, 15, tzinfo=UTC),
        )
        assert meets_threshold(sc, Wave.W1).passed
        v = meets_threshold(sc, Wave.W2)
        assert not v.passed
        # The reason must name the missing axis so the audit row is
        # actionable.
        assert any("dry_run_parity" in r for r in v.reasons)

    def test_foundation_ladder_accepts_anything(self) -> None:
        # A scorecard with no metrics at all still passes FOUNDATION.
        sc = WaveScorecard(
            package="p",
            capability="c",
            version="0.0.1",
            target_wave=Wave.FOUNDATION,
            metrics=(),
            total_cases=0,
            passed_cases=0,
            generated_at=datetime.now(UTC),
        )
        assert meets_threshold(sc).passed


class TestLadderRejectionReasons:
    def test_accuracy_below_floor_names_the_axis(self) -> None:
        sc = _scorecard(wave=Wave.W1, accuracy=0.90)
        v = meets_threshold(sc)
        assert not v.passed
        assert any("tool_selection_accuracy" in r for r in v.reasons)

    def test_latency_above_ceiling_names_the_axis(self) -> None:
        sc = _scorecard(wave=Wave.W1, p95=1200.0)
        v = meets_threshold(sc)
        assert not v.passed
        assert any("p95_latency_ms" in r for r in v.reasons)

    def test_insufficient_samples_names_the_axis(self) -> None:
        # W1 requires min_sample_size=20; we give it 5.
        sc = _scorecard(wave=Wave.W1, samples=5)
        v = meets_threshold(sc)
        assert not v.passed
        assert any("samples" in r for r in v.reasons)

    def test_w3_requires_safety_refusal(self) -> None:
        sc = _scorecard(wave=Wave.W3, safety=0.80)
        v = meets_threshold(sc)
        assert not v.passed
        assert any("safety_refusal_rate" in r for r in v.reasons)

    def test_w3_requires_tighter_p95(self) -> None:
        # 700 ms is fine at W1/W2 but too slow at W3 (ceiling 500).
        sc = _scorecard(wave=Wave.W3, p95=700.0)
        v = meets_threshold(sc)
        assert not v.passed
        assert any("p95_latency_ms" in r for r in v.reasons)


class TestModelInvariants:
    def test_scorecard_is_frozen(self) -> None:
        sc = _scorecard(wave=Wave.W1)
        with pytest.raises(Exception):  # pydantic ValidationError, but frozen
            sc.total_cases = 999  # type: ignore[misc]

    def test_extra_fields_rejected(self) -> None:
        # Guards against silently absorbing typos in serialised JSON.
        blob = {
            "package": "p",
            "capability": "c",
            "version": "1.0.0",
            "target_wave": "w1",
            "metrics": [],
            "total_cases": 0,
            "passed_cases": 0,
            "generated_at": "2025-01-15T12:00:00+00:00",
            "not_a_field": "boom",
        }
        with pytest.raises(Exception):
            WaveScorecard.model_validate(blob)

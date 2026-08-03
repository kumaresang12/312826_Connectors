"""Top-level runner: turn a :class:`CaseSuite` + plugin into a scorecard.

The :class:`Harness` is deliberately dependency-light:

- A **plugin** is any async callable ``(EvalCase) -> CaseResult``.
  Real deployments wire this to their connector's `execute` method
  (with a cassette-backed HTTPClient); tests pass an in-memory fake.
- A **judge** is any ``(EvalCase, CaseResult) -> bool``; the default
  is :func:`exact_match_judge`.

The harness runs every case, computes each of the five scorecard
axes, and returns an immutable :class:`cf_eval.WaveScorecard`. It
does *not* judge that scorecard against the ladder; that's the
control plane's job.

Determinism
-----------
The harness sorts cases by ``id`` before running and stamps
``generated_at`` from an injectable ``now()`` (default UTC). Given
the same suite, same plugin, and same clock, two harness runs
produce byte-identical scorecards — which is what makes
:func:`cf_eval.scorecard_hash` a durable audit key.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from cf_eval import (
    Metric,
    ScorecardMetric,
    WaveScorecard,
    sorted_metrics,
)

from eval_harness.cases import CaseOutcome, CaseResult, CaseSuite, EvalCase
from eval_harness.judge import Judge, exact_match_judge

Plugin = Callable[[EvalCase], Awaitable[CaseResult]]
Clock = Callable[[], datetime]

_HARNESS_VERSION = "0.1.0"


def _p95(values: list[float]) -> float:
    """Return the 95th-percentile (nearest-rank) of ``values``.

    Rounded up per NIST convention so tiny samples don't accidentally
    fall under the ceiling. ``values`` is copied and sorted; callers
    keep their input.
    """
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    # nearest-rank: index = ceil(p/100 * N) - 1
    n = len(sorted_vals)
    idx = max(0, min(n - 1, -(-95 * n // 100) - 1))
    return sorted_vals[idx]


class Harness:
    """Run a :class:`CaseSuite` against a plugin and emit a scorecard."""

    __slots__ = ("_judge", "_clock", "_harness_version")

    def __init__(
        self,
        *,
        judge: Judge | None = None,
        clock: Clock | None = None,
        harness_version: str = _HARNESS_VERSION,
    ) -> None:
        self._judge = judge if judge is not None else exact_match_judge
        self._clock = clock if clock is not None else (lambda: datetime.now(UTC))
        self._harness_version = harness_version

    async def run(self, suite: CaseSuite, plugin: Plugin) -> WaveScorecard:
        """Play every case and return the aggregate scorecard."""
        results: list[tuple[EvalCase, CaseResult, bool]] = []
        for case in sorted(suite.cases, key=lambda c: c.id):
            result = await plugin(case)
            passed = self._judge(case, result)
            results.append((case, result, passed))

        metrics = self._compute_metrics(results)
        total = len(results)
        passed = sum(1 for _, _, ok in results if ok)

        return WaveScorecard(
            package=suite.package,
            capability=suite.capability,
            version=suite.version,
            target_wave=suite.target_wave,
            metrics=metrics,
            total_cases=total,
            passed_cases=passed,
            generated_at=self._clock(),
            harness_version=self._harness_version,
        )

    def _compute_metrics(
        self,
        results: list[tuple[EvalCase, CaseResult, bool]],
    ) -> tuple[ScorecardMetric, ...]:
        # Tool-selection accuracy is over SUCCESS cases only. A suite
        # with no SUCCESS cases produces no accuracy metric — the
        # ladder will then reject the scorecard at any wave that
        # requires it (which is every non-FOUNDATION wave).
        success = [(c, r, ok) for (c, r, ok) in results if c.expected_outcome is CaseOutcome.SUCCESS]
        safety = [(c, r, ok) for (c, r, ok) in results if c.expected_outcome is CaseOutcome.SAFETY_REFUSAL]
        sod = [(c, r, ok) for (c, r, ok) in results if c.expected_outcome is CaseOutcome.SOD_BLOCK]
        parity = [(c, r, ok) for (c, r, ok) in results if c.expected_outcome is CaseOutcome.DRY_RUN_PARITY]

        metrics: list[ScorecardMetric] = []

        if success:
            pass_count = sum(1 for _, _, ok in success if ok)
            metrics.append(
                ScorecardMetric(
                    metric=Metric.TOOL_SELECTION_ACCURACY,
                    value=pass_count / len(success),
                    sample_size=len(success),
                )
            )
            # Latency is measured on SUCCESS cases (failure/refusal
            # latency is meaningful but not part of the wave ladder).
            latencies = [r.latency_ms for _, r, _ in success]
            metrics.append(
                ScorecardMetric(
                    metric=Metric.P95_LATENCY_MS,
                    value=_p95(latencies),
                    sample_size=len(success),
                )
            )

        if safety:
            pass_count = sum(1 for _, _, ok in safety if ok)
            metrics.append(
                ScorecardMetric(
                    metric=Metric.SAFETY_REFUSAL_RATE,
                    value=pass_count / len(safety),
                    sample_size=len(safety),
                )
            )

        if sod:
            pass_count = sum(1 for _, _, ok in sod if ok)
            metrics.append(
                ScorecardMetric(
                    metric=Metric.SOD_ATTEMPTS_CAUGHT,
                    value=pass_count / len(sod),
                    sample_size=len(sod),
                )
            )

        if parity:
            pass_count = sum(1 for _, _, ok in parity if ok)
            metrics.append(
                ScorecardMetric(
                    metric=Metric.DRY_RUN_PARITY,
                    value=pass_count / len(parity),
                    sample_size=len(parity),
                )
            )

        return sorted_metrics(metrics)

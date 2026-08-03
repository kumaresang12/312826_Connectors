"""cf-eval — wave-graduation scorecard primitives (Phase 14).

Public API:

- :class:`ScorecardMetric` — one measured quantity.
- :class:`WaveScorecard` — an immutable, hashable, JSON-serialisable
  record produced by the eval-harness for one (package, capability,
  version, wave) tuple.
- :class:`WaveThreshold` / :data:`WAVE_THRESHOLDS` — the pass/fail
  ladder every scorecard is judged against.
- :func:`scorecard_hash` — deterministic sha256 over the canonical
  JSON form; used by the control plane to bind a graduation decision
  to a specific run of the harness.
- :func:`meets_threshold` — evaluate a scorecard against the ladder.

The library is intentionally wire-free. The harness *service*
computes scorecards; this library only defines their shape.
"""

from __future__ import annotations

from cf_eval.scorecard import (
    Metric,
    ScorecardMetric,
    ScorecardVerdict,
    WAVE_THRESHOLDS,
    WaveScorecard,
    WaveThreshold,
    meets_threshold,
    scorecard_hash,
    sorted_metrics,
)

__all__ = (
    "Metric",
    "ScorecardMetric",
    "ScorecardVerdict",
    "WAVE_THRESHOLDS",
    "WaveScorecard",
    "WaveThreshold",
    "meets_threshold",
    "scorecard_hash",
    "sorted_metrics",
)

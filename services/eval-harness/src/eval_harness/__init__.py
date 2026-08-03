"""eval-harness — cassette-driven wave-graduation runner (Phase 14).

Public API:

- :class:`EvalCase` / :class:`CaseSuite` — the on-disk cassette
  format for one wave-graduation eval.
- :class:`CaseOutcome` — what happened when a case was played.
- :class:`Judge` — the pluggable comparator between expected and
  actual outcomes (default: :func:`exact_match_judge`).
- :class:`Harness` — the top-level runner. Given a plugin callable
  and a suite, produces a :class:`cf_eval.WaveScorecard`.
"""

from __future__ import annotations

from eval_harness.cases import (
    CaseOutcome,
    CaseResult,
    CaseSuite,
    EvalCase,
    load_suite,
)
from eval_harness.harness import Harness, Plugin
from eval_harness.judge import Judge, exact_match_judge

__all__ = (
    "CaseOutcome",
    "CaseResult",
    "CaseSuite",
    "EvalCase",
    "Harness",
    "Judge",
    "Plugin",
    "exact_match_judge",
    "load_suite",
)

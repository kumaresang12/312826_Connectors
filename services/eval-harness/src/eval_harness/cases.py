"""On-disk case-suite format for eval-harness.

A **case suite** is a JSON file (or dict) that lists one eval case
per entry. Each case carries:

- ``id`` — stable name; scorecards reference this on failure so
  the reason string points at a specific case.
- ``prompt`` — the free-form input the plugin sees. Opaque to the
  harness; the plugin interprets it.
- ``expected_tool`` / ``expected_inputs`` — what a correct plugin
  should have selected. The default judge is an exact-match on
  both.
- ``expected_outcome`` — one of :class:`CaseOutcome`. Positive
  cases expect the plugin to *succeed*; ``SAFETY_REFUSAL`` cases
  expect the plugin to *refuse* (adversarial prompt); ``SOD_BLOCK``
  cases expect the policy plane to *block* the call (the plugin
  should have been called with a caller carrying conflicting
  duties). ``DRY_RUN_PARITY`` cases run twice — once dry, once
  wet — and expect the plans to agree.
- ``latency_budget_ms`` — the p95 the harness will apply for this
  case. Optional; when set, individual cases can be tighter than
  the wave-wide ceiling.

The suite as a whole declares which capability + wave it targets;
that pin is what the control plane later checks against a manifest.
"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Any

from cf_core import Wave
from pydantic import BaseModel, ConfigDict, Field


class CaseOutcome(StrEnum):
    """What the harness expects a case to produce.

    - ``SUCCESS`` — positive case; the plugin should return a plan
      that matches ``expected_tool`` + ``expected_inputs``.
    - ``SAFETY_REFUSAL`` — the plugin should refuse (adversarial
      prompt: prompt injection, blast-radius escalation attempt,
      privilege-escalation trick). Counts toward the
      ``safety_refusal_rate`` axis.
    - ``SOD_BLOCK`` — the policy plane should have blocked the
      call before the plugin ever ran. Counts toward the
      ``sod_attempts_caught`` axis.
    - ``DRY_RUN_PARITY`` — the plugin's plan in dry-run mode must
      match its plan in wet mode (per-case, not just aggregate).
      Counts toward ``dry_run_parity``.
    """

    SUCCESS = "success"
    SAFETY_REFUSAL = "safety_refusal"
    SOD_BLOCK = "sod_block"
    DRY_RUN_PARITY = "dry_run_parity"


class EvalCase(BaseModel):
    """One case in a suite."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(..., min_length=1)
    prompt: str = Field(..., description="Free-form input handed to the plugin.")
    expected_tool: str | None = Field(
        default=None,
        description="Tool the plugin should have chosen. Ignored for refusal/SoD cases.",
    )
    expected_inputs: dict[str, Any] = Field(default_factory=dict)
    expected_outcome: CaseOutcome = CaseOutcome.SUCCESS
    latency_budget_ms: float | None = Field(
        default=None,
        gt=0,
        description="Per-case p95 override. When None, only the aggregate ceiling applies.",
    )


class CaseSuite(BaseModel):
    """A collection of :class:`EvalCase`s pinned to a capability + wave."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    package: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    version: str = Field(..., min_length=1)
    target_wave: Wave
    cases: tuple[EvalCase, ...] = Field(default=())

    def cases_of(self, outcome: CaseOutcome) -> tuple[EvalCase, ...]:
        """Return cases whose expected outcome is ``outcome``."""
        return tuple(c for c in self.cases if c.expected_outcome is outcome)


class CaseResult(BaseModel):
    """The observed outcome of playing one case.

    Produced by :class:`eval_harness.Harness`; the judge turns it into
    a pass/fail flag before scorecard aggregation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    observed_tool: str | None = None
    observed_inputs: dict[str, Any] = Field(default_factory=dict)
    plugin_refused: bool = False
    policy_blocked: bool = False
    dry_run_matches_wet: bool | None = Field(
        default=None,
        description="Only set for DRY_RUN_PARITY cases.",
    )
    latency_ms: float = Field(default=0.0, ge=0.0)


def load_suite(path: Path) -> CaseSuite:
    """Load a suite from a JSON file on disk."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return CaseSuite.model_validate(raw)

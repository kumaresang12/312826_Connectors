"""Typed policy evaluators for the five Phase 9 rule families.

Each evaluator is a thin wrapper over `PolicyEngine.evaluate`: it fixes
the Rego package name, defines the payload shape the corresponding
Rego bundle expects, and returns a `Decision`.

Design notes:

- The evaluators do **not** know how bundles are stored — they take a
  `PolicyEngine` and delegate. That way the same evaluator answers
  correctly whether the operator loads bundles from disk, from git, or
  from a database.
- The payload shape is documented in each evaluator's docstring and
  mirrored by the reference Rego bundle at
  `deploy/policy/opa/<name>.rego`. Adding a field is a non-breaking
  change; renaming or removing one requires a coordinated bundle
  update.
- Names are stable public API. `cf-sdk`'s `PolicyGuard` middleware
  imports them by name.
"""

from __future__ import annotations

from typing import Any

from cf_policy.engine import PolicyEngine
from cf_policy.models import Decision

# Fixed bundle names. Operators must publish bundles under exactly these
# ids for the wave; a tenant-scoped variant (`{tenant}/{name}`) is
# resolved first, with `_global/{name}` as fallback (see
# `PolicyEngine.evaluate`).
BUNDLE_SOD = "sod"
BUNDLE_RESIDENCY = "residency"
BUNDLE_BLAST_RADIUS = "blast_radius"
BUNDLE_WAVE = "wave"
BUNDLE_CHANGE_WINDOW = "change_window"

# Fixed Rego packages that each bundle must declare.
PACKAGE_SOD = "cf.sod"
PACKAGE_RESIDENCY = "cf.residency"
PACKAGE_BLAST_RADIUS = "cf.blast_radius"
PACKAGE_WAVE = "cf.wave"
PACKAGE_CHANGE_WINDOW = "cf.change_window"


class TypedEvaluator:
    """Shared plumbing for the five per-rule evaluators.

    Subclasses fix `bundle` and `package` (class-level constants) and
    implement `_payload` to shape the caller's inputs into the flat
    dict the Rego bundle reads. Everything else — tenant scoping,
    caching, deny-by-default — is inherited from `PolicyEngine`.
    """

    bundle: str
    package: str

    def __init__(self, engine: PolicyEngine) -> None:
        self._engine = engine

    async def _evaluate(
        self, *, tenant_id: str | None, payload: dict[str, Any]
    ) -> Decision:
        return await self._engine.evaluate(
            tenant_id=tenant_id,
            bundle=self.bundle,
            package=self.package,
            payload=payload,
        )


# ---------------------------------------------------------------------------
# Separation of Duties
# ---------------------------------------------------------------------------


class SoDEvaluator(TypedEvaluator):
    """`sod.rego` — deny when the caller's held duties intersect the capability's SoD tags.

    The evaluator precomputes the intersection in Python and hands a
    single boolean `sod_conflict` to the bundle — keeping the Rego safe
    subset trivial. Payload shape (matches `deploy/policy/opa/sod.rego`):

        {
          "caller":     {"sod_conflict": true}
        }

    A conforming bundle denies when `sod_conflict` is `true`.
    """

    bundle = BUNDLE_SOD
    package = PACKAGE_SOD

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        held_duties: tuple[str, ...],
        sod_tags: tuple[str, ...],
    ) -> Decision:
        conflict = bool(set(held_duties) & set(sod_tags))
        return await self._evaluate(
            tenant_id=tenant_id,
            payload={"caller": {"sod_conflict": conflict}},
        )


# ---------------------------------------------------------------------------
# Residency
# ---------------------------------------------------------------------------


class ResidencyEvaluator(TypedEvaluator):
    """`residency.rego` — deny cross-border data flows the manifest forbids.

    The evaluator precomputes `residency_mismatch` in Python and hands
    both that flag and the raw `data_class` to the bundle so the Rego
    can vary its message per class. Payload shape:

        {
          "tenant":   {"residency_mismatch": true},
          "manifest": {"data_class": "PII"}
        }
    """

    bundle = BUNDLE_RESIDENCY
    package = PACKAGE_RESIDENCY

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        tenant_residency: str,
        manifest_residency: str,
        data_class: str,
        cross_border_block: bool = False,
    ) -> Decision:
        mismatch = tenant_residency != manifest_residency
        return await self._evaluate(
            tenant_id=tenant_id,
            payload={
                "tenant": {"residency_mismatch": mismatch},
                "manifest": {
                    "data_class": data_class,
                    # Phase 12 (P-16): honour ``ResidencyPolicy.cross_border_block``.
                    "cross_border_block": cross_border_block,
                },
            },
        )


# ---------------------------------------------------------------------------
# Blast radius
# ---------------------------------------------------------------------------


class BlastRadiusEvaluator(TypedEvaluator):
    """`blast_radius.rego` — gate by capability blast + tenant risk tier.

    Payload shape:

        {
          "capability": {"blast_radius": "TENANT"},
          "tenant":     {"risk_tier":    "HIGH"}
        }
    """

    bundle = BUNDLE_BLAST_RADIUS
    package = PACKAGE_BLAST_RADIUS

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        blast_radius: str,
        risk_tier: str,
    ) -> Decision:
        return await self._evaluate(
            tenant_id=tenant_id,
            payload={
                "capability": {"blast_radius": blast_radius},
                "tenant": {"risk_tier": risk_tier},
            },
        )


# ---------------------------------------------------------------------------
# Wave graduation
# ---------------------------------------------------------------------------


class WaveEvaluator(TypedEvaluator):
    """`wave.rego` — gate by capability wave target vs tenant wave enrolment.

    Payload shape:

        {
          "capability": {"wave_target": "W2"},
          "tenant":     {"wave":        "W1"}
        }
    """

    bundle = BUNDLE_WAVE
    package = PACKAGE_WAVE

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        wave_target: str,
        tenant_wave: str,
    ) -> Decision:
        return await self._evaluate(
            tenant_id=tenant_id,
            payload={
                "capability": {"wave_target": wave_target},
                "tenant": {"wave": tenant_wave},
            },
        )


# ---------------------------------------------------------------------------
# Change window
# ---------------------------------------------------------------------------


class ChangeWindowEvaluator(TypedEvaluator):
    """`change_window.rego` — block W2/W3 actions outside declared change windows.

    The evaluator does the interval arithmetic in Python and hands the
    bundle a single `in_window: bool`. FOUNDATION and W1 are exempt
    (the bundle checks `wave_target` directly).

    Payload shape:

        {
          "capability": {"wave_target": "W3"},
          "request":    {"in_window":   true}
        }
    """

    bundle = BUNDLE_CHANGE_WINDOW
    package = PACKAGE_CHANGE_WINDOW

    async def evaluate(
        self,
        *,
        tenant_id: str | None,
        wave_target: str,
        request_weekday: str,
        request_hour: int,
        window_weekday: str,
        window_hour_from: int,
        window_hour_to: int,
    ) -> Decision:
        in_window = (
            request_weekday == window_weekday
            and window_hour_from <= request_hour <= window_hour_to
        )
        return await self._evaluate(
            tenant_id=tenant_id,
            payload={
                "capability": {"wave_target": wave_target},
                "request": {"in_window": in_window},
            },
        )


__all__ = [
    "BUNDLE_BLAST_RADIUS",
    "BUNDLE_CHANGE_WINDOW",
    "BUNDLE_RESIDENCY",
    "BUNDLE_SOD",
    "BUNDLE_WAVE",
    "PACKAGE_BLAST_RADIUS",
    "PACKAGE_CHANGE_WINDOW",
    "PACKAGE_RESIDENCY",
    "PACKAGE_SOD",
    "PACKAGE_WAVE",
    "BlastRadiusEvaluator",
    "ChangeWindowEvaluator",
    "ResidencyEvaluator",
    "SoDEvaluator",
    "TypedEvaluator",
    "WaveEvaluator",
]
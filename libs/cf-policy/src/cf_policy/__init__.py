"""Deny-by-default policy engine for the connector framework.

Public surface:

- `Decision` — evaluation result (matches the shape used by the OPA
  client so callers can treat both interchangeably).
- `PolicyBundle` — a compiled bundle keyed by `bundle_id`.
- `BundleStore` protocol + `InMemoryBundleStore`.
- `PolicyEngine` — evaluates `(bundle_id, package, input)` against the
  resolved bundle. Tenant-scoped lookup with global fallback.
- `PolicyCompileError`, `PolicyEvaluationError`.
"""

from cf_policy.engine import PolicyEngine, resolve_bundle_id
from cf_policy.errors import PolicyCompileError, PolicyEvaluationError
from cf_policy.evaluators import (
    BUNDLE_BLAST_RADIUS,
    BUNDLE_CHANGE_WINDOW,
    BUNDLE_RESIDENCY,
    BUNDLE_SOD,
    BUNDLE_WAVE,
    PACKAGE_BLAST_RADIUS,
    PACKAGE_CHANGE_WINDOW,
    PACKAGE_RESIDENCY,
    PACKAGE_SOD,
    PACKAGE_WAVE,
    BlastRadiusEvaluator,
    ChangeWindowEvaluator,
    ResidencyEvaluator,
    SoDEvaluator,
    TypedEvaluator,
    WaveEvaluator,
)
from cf_policy.loader import load_bundles_from_dir
from cf_policy.models import Decision, PolicyBundle
from cf_policy.store import BundleStore, InMemoryBundleStore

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
    "BundleStore",
    "ChangeWindowEvaluator",
    "Decision",
    "InMemoryBundleStore",
    "PolicyBundle",
    "PolicyCompileError",
    "PolicyEngine",
    "PolicyEvaluationError",
    "ResidencyEvaluator",
    "SoDEvaluator",
    "TypedEvaluator",
    "WaveEvaluator",
    "load_bundles_from_dir",
    "resolve_bundle_id",
]

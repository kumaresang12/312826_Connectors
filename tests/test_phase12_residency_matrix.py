"""Phase 12: residency deny table for GXP / RESTRICTED + cross-border block.

Phase 9's ``test_phase9_policy_matrix.py`` established the PII / PHI /
FINANCIAL cross-border deny cases. Phase 12 extends the bundle to
cover GXP / RESTRICTED and adds the ``cross_border_block`` flag; this
file locks the additions.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from cf_policy import (
    InMemoryBundleStore,
    PolicyEngine,
    ResidencyEvaluator,
    load_bundles_from_dir,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BUNDLES = _REPO_ROOT / "deploy" / "policy" / "opa"


@pytest.fixture
async def engine() -> PolicyEngine:
    store = InMemoryBundleStore()
    eng = PolicyEngine(store)
    for bundle in load_bundles_from_dir(_BUNDLES):
        await store.put(bundle)
        await eng.compile_bundle(bundle)
    return eng


async def test_residency_denies_gxp_cross_border(engine: PolicyEngine) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="US",
        data_class="GXP",
    )
    assert decision.allow is False


async def test_residency_denies_restricted_cross_border(
    engine: PolicyEngine,
) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="US",
        data_class="RESTRICTED",
    )
    assert decision.allow is False


async def test_cross_border_block_denies_public_data(
    engine: PolicyEngine,
) -> None:
    """PUBLIC would normally allow, but cross_border_block overrides
    that for GxP / PRC tenants."""
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="US",
        data_class="PUBLIC",
        cross_border_block=True,
    )
    assert decision.allow is False


async def test_cross_border_block_allows_in_region(
    engine: PolicyEngine,
) -> None:
    """In-region traffic passes even with the block flag on."""
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="EU",
        data_class="GXP",
        cross_border_block=True,
    )
    assert decision.allow is True


async def test_gxp_allows_in_region(engine: PolicyEngine) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="EU",
        data_class="GXP",
    )
    assert decision.allow is True
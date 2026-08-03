"""Phase 9 allow/deny matrix.

Exercises each of the five typed evaluators against the on-disk Rego
bundles in `deploy/policy/opa/`. Guards against silent breakage when
either the bundle text or the evaluator payload shape drifts.

The wheel-upload wave-mismatch case lives in
`services/control-plane-api/tests/test_wheel.py` (near the other
manifest checks); this file focuses on the runtime edge.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cf_policy import (
    BlastRadiusEvaluator,
    ChangeWindowEvaluator,
    InMemoryBundleStore,
    PolicyEngine,
    ResidencyEvaluator,
    SoDEvaluator,
    WaveEvaluator,
    load_bundles_from_dir,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BUNDLES = _REPO_ROOT / "deploy" / "policy" / "opa"


@pytest.fixture()
async def engine() -> PolicyEngine:
    store = InMemoryBundleStore()
    eng = PolicyEngine(store)
    for bundle in load_bundles_from_dir(_BUNDLES):
        await store.put(bundle)
        await eng.compile_bundle(bundle)
    return eng


# ---------------------------------------------------------------------------
# SoD
# ---------------------------------------------------------------------------


async def test_sod_denies_on_conflict(engine: PolicyEngine) -> None:
    ev = SoDEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        held_duties=("approve_payment",),
        sod_tags=("approve_payment",),
    )
    assert decision.allow is False
    assert any("sod violation" in r for r in decision.reasons)


async def test_sod_allows_when_no_overlap(engine: PolicyEngine) -> None:
    ev = SoDEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        held_duties=("approve_payment",),
        sod_tags=("issue_payment",),
    )
    assert decision.allow is True


# ---------------------------------------------------------------------------
# Residency
# ---------------------------------------------------------------------------


async def test_residency_denies_pii_cross_border(engine: PolicyEngine) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="US",
        data_class="PII",
    )
    assert decision.allow is False


async def test_residency_allows_public_data_cross_border(
    engine: PolicyEngine,
) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="US",
        data_class="PUBLIC",
    )
    assert decision.allow is True


async def test_residency_allows_in_region(engine: PolicyEngine) -> None:
    ev = ResidencyEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        tenant_residency="EU",
        manifest_residency="EU",
        data_class="PII",
    )
    assert decision.allow is True


# ---------------------------------------------------------------------------
# Blast radius
# ---------------------------------------------------------------------------


async def test_blast_radius_denies_high_risk_on_tenant_blast(
    engine: PolicyEngine,
) -> None:
    ev = BlastRadiusEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None, blast_radius="TENANT", risk_tier="HIGH"
    )
    assert decision.allow is False


async def test_blast_radius_denies_global_regardless_of_tier(
    engine: PolicyEngine,
) -> None:
    ev = BlastRadiusEvaluator(engine)
    for tier in ("LOW", "MEDIUM", "HIGH"):
        decision = await ev.evaluate(
            tenant_id=None, blast_radius="GLOBAL", risk_tier=tier
        )
        assert decision.allow is False, f"GLOBAL blast must never allow (tier={tier})"


async def test_blast_radius_allows_low_risk_tenant_blast(engine: PolicyEngine) -> None:
    ev = BlastRadiusEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None, blast_radius="TENANT", risk_tier="LOW"
    )
    assert decision.allow is True


# ---------------------------------------------------------------------------
# Wave
# ---------------------------------------------------------------------------


async def test_wave_allows_foundation_on_any_tenant(engine: PolicyEngine) -> None:
    ev = WaveEvaluator(engine)
    for tenant_wave in ("FOUNDATION", "W1", "W2", "W3"):
        decision = await ev.evaluate(
            tenant_id=None, wave_target="FOUNDATION", tenant_wave=tenant_wave
        )
        assert decision.allow is True


async def test_wave_denies_w3_on_w2_tenant(engine: PolicyEngine) -> None:
    ev = WaveEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None, wave_target="W3", tenant_wave="W2"
    )
    assert decision.allow is False


async def test_wave_allows_w2_on_w3_tenant(engine: PolicyEngine) -> None:
    ev = WaveEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None, wave_target="W2", tenant_wave="W3"
    )
    assert decision.allow is True


# ---------------------------------------------------------------------------
# Change window
# ---------------------------------------------------------------------------


async def test_change_window_allows_foundation_regardless_of_time(
    engine: PolicyEngine,
) -> None:
    ev = ChangeWindowEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        wave_target="FOUNDATION",
        request_weekday="mon",
        request_hour=12,
        window_weekday="sat",
        window_hour_from=2,
        window_hour_to=4,
    )
    assert decision.allow is True


async def test_change_window_allows_w3_inside_window(engine: PolicyEngine) -> None:
    ev = ChangeWindowEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        wave_target="W3",
        request_weekday="sat",
        request_hour=3,
        window_weekday="sat",
        window_hour_from=2,
        window_hour_to=4,
    )
    assert decision.allow is True


async def test_change_window_denies_w3_outside_window(engine: PolicyEngine) -> None:
    ev = ChangeWindowEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        wave_target="W3",
        request_weekday="sat",
        request_hour=5,
        window_weekday="sat",
        window_hour_from=2,
        window_hour_to=4,
    )
    assert decision.allow is False


async def test_change_window_denies_w3_on_wrong_day(engine: PolicyEngine) -> None:
    ev = ChangeWindowEvaluator(engine)
    decision = await ev.evaluate(
        tenant_id=None,
        wave_target="W3",
        request_weekday="mon",
        request_hour=3,
        window_weekday="sat",
        window_hour_from=2,
        window_hour_to=4,
    )
    assert decision.allow is False

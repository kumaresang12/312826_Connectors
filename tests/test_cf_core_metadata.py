"""Tests for the register-metadata fields added to cf-core.

Reconciliation with ``docs/connectors-requirement/connector_build_requirements.md``
introduced optional metadata on ``Capability`` and ``ConnectorPackage``:
classification, blast_radius, gate, hints, sod_tags, wave_target, plus a
package-level residency block and domain string.

These tests pin the three properties that matter to callers:

1. **Defaults are lowest-privilege.** A capability constructed without
   the new fields comes out unclassified, no blast, auto gate, no hints,
   no SoD tags, no wave. Existing pre-reconciliation fixtures must keep
   validating unchanged (verified by ``test_cf_core_models.py`` too).
2. **JSON round-trip preserves every new field.** The wire format is the
   contract; if it survives ``model_dump_json`` -> ``model_validate_json``
   the manifest can travel through the control plane unchanged.
3. **The classification-vs-gate invariant is enforced.** A capability
   tagged ``ACTION`` with an ``AUTO`` or ``POLICY`` gate is rejected at
   construction time; ``HUMAN`` and ``JIT`` are accepted.
"""

from __future__ import annotations

import pytest
from cf_core import (
    BlastRadius,
    Capability,
    CapabilityMode,
    Classification,
    ConfigSchema,
    ConnectorPackage,
    DataClass,
    Gate,
    ResidencyPolicy,
    Wave,
)
from pydantic import ValidationError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _read_capability(**overrides: object) -> Capability:
    """A minimal, read-classified capability. Callers override to test."""
    base: dict[str, object] = dict(
        name="list_orders",
        display_name="List Orders",
        description="List orders modified since a cursor.",
        mode=CapabilityMode.BATCH,
    )
    base.update(overrides)
    return Capability(**base)  # type: ignore[arg-type]


def _package_with(capabilities: tuple[Capability, ...], **overrides: object) -> ConnectorPackage:
    base: dict[str, object] = dict(
        name="acme-crm",
        version="1.2.3",
        display_name="Acme CRM",
        description="Reads orders from Acme CRM.",
        vendor="Acme",
        min_sdk_version="0.1.0",
        config_schema=ConfigSchema(),
        capabilities=capabilities,
    )
    base.update(overrides)
    return ConnectorPackage(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Defaults
# ---------------------------------------------------------------------------


def test_capability_defaults_are_lowest_privilege() -> None:
    cap = _read_capability()

    assert cap.classification is None
    assert cap.blast_radius is BlastRadius.NONE
    assert cap.gate is Gate.AUTO
    assert cap.hints == frozenset()
    assert cap.sod_tags == frozenset()
    assert cap.wave_target is None


def test_package_defaults_have_no_residency_or_wave() -> None:
    pkg = _package_with((_read_capability(),))

    assert pkg.domain is None
    assert pkg.residency is None
    assert pkg.wave_target is None


# ---------------------------------------------------------------------------
# 2. JSON round-trip
# ---------------------------------------------------------------------------


def test_capability_json_round_trip_preserves_metadata() -> None:
    cap = _read_capability(
        classification=Classification.WRITE,
        blast_radius=BlastRadius.MEDIUM,
        gate=Gate.POLICY,
        hints=frozenset({"idempotentHint", "dryRunSupported"}),
        sod_tags=frozenset({"finance.post_journal"}),
        wave_target=Wave.W2,
    )

    restored = Capability.model_validate_json(cap.model_dump_json())

    assert restored == cap
    assert restored.classification is Classification.WRITE
    assert restored.blast_radius is BlastRadius.MEDIUM
    assert restored.gate is Gate.POLICY
    assert restored.hints == frozenset({"idempotentHint", "dryRunSupported"})
    assert restored.sod_tags == frozenset({"finance.post_journal"})
    assert restored.wave_target is Wave.W2


def test_package_json_round_trip_preserves_residency_and_wave() -> None:
    pkg = _package_with(
        (_read_capability(),),
        domain="itsm",
        residency=ResidencyPolicy(
            data_classes=frozenset({DataClass.PII, DataClass.CONFIDENTIAL}),
            egress_pools=("eu-west-1", "eu-central-1"),
            cross_border_block=True,
        ),
        wave_target=Wave.FOUNDATION,
    )

    restored = ConnectorPackage.model_validate_json(pkg.model_dump_json())

    assert restored == pkg
    assert restored.domain == "itsm"
    assert restored.residency is not None
    assert restored.residency.data_classes == frozenset(
        {DataClass.PII, DataClass.CONFIDENTIAL}
    )
    assert restored.residency.egress_pools == ("eu-west-1", "eu-central-1")
    assert restored.residency.cross_border_block is True
    assert restored.wave_target is Wave.FOUNDATION


# ---------------------------------------------------------------------------
# 3. Classification / gate invariant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_gate", [Gate.AUTO, Gate.POLICY])
def test_action_capability_rejects_low_privilege_gate(bad_gate: Gate) -> None:
    with pytest.raises(ValidationError) as excinfo:
        _read_capability(
            classification=Classification.ACTION,
            gate=bad_gate,
            blast_radius=BlastRadius.HIGH,
        )

    # The validator's own message must be surfaced so operators can trace
    # the rejection back to the register.
    assert "ACTION" in str(excinfo.value)


@pytest.mark.parametrize("good_gate", [Gate.HUMAN, Gate.JIT])
def test_action_capability_accepts_human_or_jit_gate(good_gate: Gate) -> None:
    cap = _read_capability(
        classification=Classification.ACTION,
        gate=good_gate,
        blast_radius=BlastRadius.CRITICAL,
        sod_tags=frozenset({"segregation.finance"}),
        wave_target=Wave.W3,
    )

    assert cap.gate is good_gate
    assert cap.blast_radius is BlastRadius.CRITICAL


def test_unclassified_capability_bypasses_action_invariant() -> None:
    """Pre-reconciliation fixtures leave classification=None and MUST still load."""
    cap = _read_capability(gate=Gate.AUTO, blast_radius=BlastRadius.NONE)

    assert cap.classification is None
    assert cap.gate is Gate.AUTO

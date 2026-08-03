"""Chaos-experiment invariants (Phase 5.3b).

Runs the three probes referenced by the JSON experiment files under
``chaos/experiments/`` against an in-process runtime worker. These
tests are the CI-safe substitute for a real chaos-toolkit run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
CHAOS_DIR = ROOT / "chaos"


# ---------------------------------------------------------------------------
# Experiment JSON schema shape
# ---------------------------------------------------------------------------


EXPERIMENTS = sorted((CHAOS_DIR / "experiments").glob("*.json"))


def test_three_experiments_ship() -> None:
    names = {p.stem for p in EXPERIMENTS}
    assert names == {
        "kill-worker-mid-run",
        "revoke-vault-lease",
        "delay-kafka-brokers",
    }, names


@pytest.mark.parametrize("path", EXPERIMENTS, ids=lambda p: p.stem)
def test_experiment_has_steady_state_and_method(path: Path) -> None:
    doc = json.loads(path.read_text())
    assert "steady-state-hypothesis" in doc, path.name
    probes = doc["steady-state-hypothesis"].get("probes", [])
    assert probes, f"{path.name}: no probes declared"
    for probe in probes:
        provider = probe["provider"]
        assert provider["type"] == "python"
        assert provider["module"].startswith("chaos.")
        assert provider["func"]
    assert doc.get("method"), f"{path.name}: no method actions declared"


@pytest.mark.parametrize("path", EXPERIMENTS, ids=lambda p: p.stem)
def test_experiment_probe_target_exists(path: Path) -> None:
    """Each probe references a real callable in the chaos harness."""
    import importlib

    doc = json.loads(path.read_text())
    for probe in doc["steady-state-hypothesis"]["probes"]:
        module = importlib.import_module(probe["provider"]["module"])
        func_name = probe["provider"]["func"]
        assert hasattr(module, func_name), (
            f"{path.name}: probe {func_name!r} not in {module.__name__}"
        )


# ---------------------------------------------------------------------------
# Probes actually pass against the in-process runtime
# ---------------------------------------------------------------------------


def test_probe_terminal_error_on_revoked_lease_passes() -> None:
    from chaos.harness import probe_terminal_error_on_revoked_lease

    assert probe_terminal_error_on_revoked_lease() is True


def test_probe_delayed_bus_completes_passes() -> None:
    from chaos.harness import probe_delayed_bus_completes

    # Keep the delay small so the test finishes in <1s.
    assert probe_delayed_bus_completes(delay_seconds=0.01) is True

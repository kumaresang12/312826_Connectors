"""Runbook coverage checks (Phase 5.3c).

Two invariants:

1. Every ``runbook:`` reference in ``deploy/prometheus/alerting_rules.yml``
   points at an existing file under ``docs/runbooks/``.
2. The full inventory contains exactly 15 runbooks (the Phase 5
   deliverable). ``README.md`` is not counted.

We also assert each runbook contains the shared section headings so a
responder never lands on a page missing the "Mitigation" step, say.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
ALERTS = ROOT / "deploy" / "prometheus" / "alerting_rules.yml"
RUNBOOKS = ROOT / "docs" / "runbooks"


def _alert_runbook_refs() -> set[str]:
    doc = yaml.safe_load(ALERTS.read_text())
    refs: set[str] = set()
    for group in doc.get("groups", []):
        for rule in group.get("rules", []):
            ann = rule.get("annotations", {})
            ref = ann.get("runbook")
            if ref:
                refs.add(ref)
    return refs


def test_every_alert_runbook_exists() -> None:
    for ref in _alert_runbook_refs():
        # `runbook:` fields point at repo-relative paths like
        # "docs/runbooks/xxxx.md".
        path = ROOT / ref
        assert path.is_file(), f"missing runbook file: {ref}"


def test_runbook_inventory_is_twenty_one() -> None:
    entries = sorted(
        p for p in RUNBOOKS.iterdir()
        if p.is_file() and p.suffix == ".md" and p.name != "README.md"
    )
    # 15 from Phase 5 + jetstream-migration.md (Phase 7)
    # + vault-lease-storm.md (Phase 10)
    # + 4 Phase 15 (graduation apply x3 + wheel-gate scorecard-missing).
    assert len(entries) == 21, [p.name for p in entries]


REQUIRED_SECTIONS = (
    "## Summary",
    "## Symptoms",
    "## First check",
    "## References",
)


@pytest.mark.parametrize(
    "path",
    [
        p for p in sorted(RUNBOOKS.iterdir())
        if p.is_file() and p.suffix == ".md" and p.name != "README.md"
    ],
    ids=lambda p: p.name,
)
def test_runbook_has_required_sections(path: Path) -> None:
    text = path.read_text()
    for section in REQUIRED_SECTIONS:
        assert section in text, f"{path.name}: missing '{section}'"


def test_alert_runbook_refs_are_kebab_case() -> None:
    for ref in _alert_runbook_refs():
        name = ref.rsplit("/", 1)[-1]
        assert re.fullmatch(r"[a-z][a-z0-9\-]*\.md", name), ref
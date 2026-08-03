"""Game-day coverage checks (Phase 16).

Three invariants keep ``docs/gameday/`` honest:

1. Every ``alert:`` name declared in
   ``deploy/prometheus/alerting_rules.yml`` has a matching game-day
   script under ``docs/gameday/`` whose front-matter names it.
2. Every game-day script points at an alert that still exists (no
   orphan scripts).
3. Every game-day script has the five prose sections a responder
   needs — ``Preconditions``, ``Injection``, ``Expected alert(s)``,
   ``Expected runbook step``, ``Recovery`` — and its ``runbook:``
   front-matter references a real file under ``docs/runbooks/``.

Together these lock §6 DoD clause 5 ("a game-day exercise has been
run against them") into CI: an alert cannot be added, removed, or
renamed without the game-day surface moving in lockstep.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
ALERTS = ROOT / "deploy" / "prometheus" / "alerting_rules.yml"
GAMEDAY = ROOT / "docs" / "gameday"

FRONT_MATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def _alert_names() -> set[str]:
    doc = yaml.safe_load(ALERTS.read_text())
    names: set[str] = set()
    for group in doc.get("groups", []):
        for rule in group.get("rules", []):
            name = rule.get("alert")
            if name:
                names.add(name)
    return names


def _gameday_files() -> list[Path]:
    return sorted(
        p for p in GAMEDAY.iterdir()
        if p.is_file() and p.suffix == ".md" and p.name != "README.md"
    )


def _front_matter(path: Path) -> dict[str, str]:
    text = path.read_text()
    m = FRONT_MATTER_RE.match(text)
    assert m, f"{path.name}: missing YAML front-matter block"
    data = yaml.safe_load(m.group(1)) or {}
    assert isinstance(data, dict), f"{path.name}: front-matter is not a mapping"
    return data


def test_every_alert_has_a_gameday_script() -> None:
    scripts_by_alert = {_front_matter(p).get("alert"): p for p in _gameday_files()}
    missing = sorted(_alert_names() - set(scripts_by_alert))
    assert not missing, f"no gameday script for alerts: {missing}"


def test_every_gameday_script_targets_a_real_alert() -> None:
    alerts = _alert_names()
    orphans: list[str] = []
    for path in _gameday_files():
        target = _front_matter(path).get("alert")
        assert target, f"{path.name}: front-matter missing 'alert' key"
        if target not in alerts:
            orphans.append(f"{path.name} -> {target}")
    assert not orphans, f"orphan gameday scripts: {orphans}"


REQUIRED_SECTIONS = (
    "## Preconditions",
    "## Injection",
    "## Expected alert(s)",
    "## Expected runbook step",
    "## Recovery",
)


@pytest.mark.parametrize(
    "path", _gameday_files(), ids=lambda p: p.name,
)
def test_gameday_script_has_required_sections(path: Path) -> None:
    text = path.read_text()
    for section in REQUIRED_SECTIONS:
        assert section in text, f"{path.name}: missing section '{section}'"


@pytest.mark.parametrize(
    "path", _gameday_files(), ids=lambda p: p.name,
)
def test_gameday_script_runbook_reference_exists(path: Path) -> None:
    fm = _front_matter(path)
    ref = fm.get("runbook")
    assert ref, f"{path.name}: front-matter missing 'runbook' key"
    target = ROOT / ref
    assert target.is_file(), f"{path.name}: runbook ref {ref!r} does not exist"


def test_gameday_readme_present() -> None:
    readme = GAMEDAY / "README.md"
    assert readme.is_file(), "docs/gameday/README.md is required"
    body = readme.read_text()
    # The drill log is the human-facing record required by §6 DoD
    # clause 5 ("a game-day exercise has been run against them").
    assert "## Drill log" in body, "README must contain a '## Drill log' section"

"""Structural + semantic checks over the Prometheus rule files.

We don't shell out to ``promtool`` (avoids a heavy external dependency
and keeps the test hermetic in CI); instead we parse the YAML and
re-derive every SLO invariant from the target that ``docs/planning/phased_implementation.md``
declares. The SLO targets are the single source of truth: change a
threshold in ``alerting_rules.yml`` without updating the target here and
this test fails.

Covered invariants:

* Every SLI referenced by the alerts is materialised as a recording rule.
* The 12 alert names Phase 5.1 promises are present, each with the right
  ``severity`` label (page vs ticket) and burn_rate label where applicable.
* Ratio thresholds match ``budget * burn_rate`` for each (SLO target, burn
  rate) pair.
* Multi-window alerts pair a long window with a short window (both sides
  of the ``and`` reference the same SLI at different windows).
* PromQL expressions balance parentheses and are non-empty.
* ``alertmanager.yml`` routes page and ticket to distinct receivers and
  defines every receiver it routes to.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


yaml = pytest.importorskip("yaml")

DEPLOY = Path(__file__).resolve().parents[1] / "deploy" / "prometheus"

# ---------------------------------------------------------------------------
# SLO targets (single source of truth for this test)
# ---------------------------------------------------------------------------

# Ratio SLOs: target -> allowed error budget.
RATIO_SLOS: dict[str, float] = {
    # 99.9 % availability -> 0.1 % budget.
    "control_plane_api_availability": 0.001,
    # 99.5 % run-success -> 0.5 % budget.
    "run_success_rate": 0.005,
    # 99.9 % graduation apply/reject availability -> 0.1 % budget (Phase 15).
    "graduation_apply_availability": 0.001,
}

# Threshold SLOs: SLO id -> (metric bound in seconds).
THRESHOLD_SLOS: dict[str, float] = {
    "control_plane_api_latency": 0.3,   # p99 < 300 ms
    "runtime_dispatch_overhead": 0.05,  # p99 < 50 ms
}

# Google SRE multi-window multi-burn-rate table.
BURN_RATES = {
    "14.4": {"severity": "page", "long": "1h", "short": "5m"},
    "6":    {"severity": "page", "long": "6h", "short": "30m"},
    "1":    {"severity": "ticket", "long": "3d", "short": "6h"},
}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def recording_rules() -> dict:
    return yaml.safe_load((DEPLOY / "recording_rules.yml").read_text())


@pytest.fixture(scope="module")
def alerting_rules() -> dict:
    return yaml.safe_load((DEPLOY / "alerting_rules.yml").read_text())


@pytest.fixture(scope="module")
def alertmanager() -> dict:
    return yaml.safe_load((DEPLOY / "alertmanager.yml").read_text())


def _iter_rules(doc: dict, kind: str):
    for group in doc.get("groups", []):
        for rule in group.get("rules", []):
            if kind in rule:
                yield group["name"], rule


# ---------------------------------------------------------------------------
# Recording rules: shape + coverage
# ---------------------------------------------------------------------------


def test_recording_rules_parse(recording_rules: dict) -> None:
    assert isinstance(recording_rules, dict)
    assert "groups" in recording_rules
    assert recording_rules["groups"], "no groups declared"


def test_every_sli_referenced_by_alerts_is_recorded(
    recording_rules: dict, alerting_rules: dict
) -> None:
    recorded = {rule["record"] for _, rule in _iter_rules(recording_rules, "record")}
    for _, rule in _iter_rules(alerting_rules, "alert"):
        for token in re.findall(r"sli:[a-z0-9_:]+", rule["expr"]):
            assert token in recorded, (
                f"alert {rule['alert']!r} references undefined SLI {token!r}"
            )


def test_recording_rule_expressions_balance_parens(recording_rules: dict) -> None:
    for _, rule in _iter_rules(recording_rules, "record"):
        expr = rule["expr"]
        assert expr.strip(), f"empty expression for {rule['record']!r}"
        assert expr.count("(") == expr.count(")"), (
            f"unbalanced parens in recording rule {rule['record']!r}: {expr!r}"
        )


def test_recording_rule_names_use_sli_prefix(recording_rules: dict) -> None:
    for _, rule in _iter_rules(recording_rules, "record"):
        assert rule["record"].startswith("sli:"), (
            f"recording rule {rule['record']!r} must use the 'sli:' namespace"
        )


# ---------------------------------------------------------------------------
# Alerts: names, severities, burn-rate thresholds
# ---------------------------------------------------------------------------


REQUIRED_ALERTS = {
    # Availability burn-rate ladder.
    "ControlPlaneAvailabilityBudgetBurnFast":   ("page",   "14.4"),
    "ControlPlaneAvailabilityBudgetBurnMedium": ("page",   "6"),
    "ControlPlaneAvailabilityBudgetBurnSlow":   ("ticket", "1"),
    # Latency: single hard-threshold alert (no burn rate).
    "ControlPlaneLatencyHigh":                  ("page",   None),
    # Dispatch overhead: single hard-threshold alert.
    "RuntimeDispatchOverheadHigh":              ("page",   None),
    # Run-success burn-rate ladder.
    "RunSuccessBudgetBurnFast":                 ("page",   "14.4"),
    "RunSuccessBudgetBurnMedium":               ("page",   "6"),
    "RunSuccessBudgetBurnSlow":                 ("ticket", "1"),
    # Phase 15: graduation apply availability + wheel-gate pressure.
    "GraduationApplyAvailabilityBudgetBurnFast":   ("page",   "14.4"),
    "GraduationApplyAvailabilityBudgetBurnMedium": ("page",   "6"),
    "GraduationApplyAvailabilityBudgetBurnSlow":   ("ticket", "1"),
    "WheelGateScorecardMissingElevated":           ("ticket", None),
}


def test_all_required_alerts_present(alerting_rules: dict) -> None:
    have = {rule["alert"] for _, rule in _iter_rules(alerting_rules, "alert")}
    missing = set(REQUIRED_ALERTS) - have
    assert not missing, f"missing alerts: {sorted(missing)}"


@pytest.mark.parametrize("alert_name", sorted(REQUIRED_ALERTS))
def test_alert_labels_match_contract(alerting_rules: dict, alert_name: str) -> None:
    expected_sev, expected_burn = REQUIRED_ALERTS[alert_name]
    rules = {r["alert"]: r for _, r in _iter_rules(alerting_rules, "alert")}
    rule = rules[alert_name]
    labels = rule.get("labels", {})
    assert labels.get("severity") == expected_sev, (
        f"{alert_name}: severity {labels.get('severity')!r} != {expected_sev!r}"
    )
    if expected_burn is None:
        assert "burn_rate" not in labels
    else:
        assert labels.get("burn_rate") == expected_burn


def _expected_threshold(slo: str, burn_rate: str) -> float:
    return RATIO_SLOS[slo] * float(burn_rate)


# Which alert -> which SLO id in ``RATIO_SLOS``.
RATIO_ALERT_TO_SLO = {
    "ControlPlaneAvailabilityBudgetBurnFast":   "control_plane_api_availability",
    "ControlPlaneAvailabilityBudgetBurnMedium": "control_plane_api_availability",
    "ControlPlaneAvailabilityBudgetBurnSlow":   "control_plane_api_availability",
    "RunSuccessBudgetBurnFast":                 "run_success_rate",
    "RunSuccessBudgetBurnMedium":               "run_success_rate",
    "RunSuccessBudgetBurnSlow":                 "run_success_rate",
    # Phase 15 additions.
    "GraduationApplyAvailabilityBudgetBurnFast":   "graduation_apply_availability",
    "GraduationApplyAvailabilityBudgetBurnMedium": "graduation_apply_availability",
    "GraduationApplyAvailabilityBudgetBurnSlow":   "graduation_apply_availability",
}


@pytest.mark.parametrize("alert_name", sorted(RATIO_ALERT_TO_SLO))
def test_burn_rate_threshold_matches_slo(
    alerting_rules: dict, alert_name: str
) -> None:
    rules = {r["alert"]: r for _, r in _iter_rules(alerting_rules, "alert")}
    rule = rules[alert_name]
    burn_rate = rule["labels"]["burn_rate"]
    expected = _expected_threshold(RATIO_ALERT_TO_SLO[alert_name], burn_rate)
    # Every comparator ``> X`` in the expression must equal the derived threshold.
    thresholds = [float(t) for t in re.findall(r">\s*([0-9]*\.?[0-9]+)", rule["expr"])]
    assert thresholds, f"{alert_name}: expression has no numeric comparators"
    for got in thresholds:
        assert got == pytest.approx(expected, abs=1e-9), (
            f"{alert_name}: threshold {got} != budget*burn_rate {expected}"
        )


@pytest.mark.parametrize("alert_name", sorted(RATIO_ALERT_TO_SLO))
def test_burn_rate_alerts_pair_long_and_short_windows(
    alerting_rules: dict, alert_name: str
) -> None:
    rules = {r["alert"]: r for _, r in _iter_rules(alerting_rules, "alert")}
    rule = rules[alert_name]
    burn = rule["labels"]["burn_rate"]
    expected_long = BURN_RATES[burn]["long"]
    expected_short = BURN_RATES[burn]["short"]
    expr = rule["expr"]
    assert f"_{expected_long}" in expr, (
        f"{alert_name}: expression should reference the {expected_long} window"
    )
    assert f"_{expected_short}" in expr, (
        f"{alert_name}: expression should reference the {expected_short} window"
    )
    # ``and`` may sit on its own line inside a YAML block scalar; match
    # either whitespace-separated form.
    assert re.search(r"\band\b", expr), (
        f"{alert_name}: multi-window alert must AND long and short windows"
    )


def test_threshold_alerts_use_correct_seconds(alerting_rules: dict) -> None:
    rules = {r["alert"]: r for _, r in _iter_rules(alerting_rules, "alert")}
    for alert_name, slo_id in (
        ("ControlPlaneLatencyHigh", "control_plane_api_latency"),
        ("RuntimeDispatchOverheadHigh", "runtime_dispatch_overhead"),
    ):
        expected = THRESHOLD_SLOS[slo_id]
        expr = rules[alert_name]["expr"]
        seconds = [float(t) for t in re.findall(r">\s*([0-9]*\.?[0-9]+)", expr)]
        assert seconds, f"{alert_name}: no threshold in expression"
        for got in seconds:
            assert got == pytest.approx(expected, abs=1e-9), (
                f"{alert_name}: threshold {got}s != SLO {expected}s"
            )


# ---------------------------------------------------------------------------
# Alertmanager
# ---------------------------------------------------------------------------


def test_alertmanager_routes_page_and_ticket(alertmanager: dict) -> None:
    route = alertmanager["route"]
    routes = route.get("routes", [])
    severities = {
        m.split("=")[1].strip('"')
        for r in routes
        for m in r.get("matchers", [])
        if m.startswith("severity=")
    }
    assert severities == {"page", "ticket"}, severities


def test_alertmanager_receivers_are_defined(alertmanager: dict) -> None:
    defined = {r["name"] for r in alertmanager.get("receivers", [])}
    route = alertmanager["route"]
    referenced = {route["receiver"]}
    referenced.update(r["receiver"] for r in route.get("routes", []))
    missing = referenced - defined
    assert not missing, f"receivers routed to but not defined: {sorted(missing)}"


def test_alertmanager_inhibits_slow_when_fast_burns(alertmanager: dict) -> None:
    # We want the 14.4-burn page to silence the 6-burn and 1-burn variants
    # for the same SLO so responders aren't paged three times.
    rules = alertmanager.get("inhibit_rules", [])
    assert rules, "no inhibit_rules configured"
    sources_burn = {
        m.split("=")[1].strip('"')
        for rule in rules
        for m in rule.get("source_matchers", [])
        if m.startswith("burn_rate=")
    }
    assert "14.4" in sources_burn, "fast burn (14.4) should be an inhibit source"
    equal_labels = {label for rule in rules for label in rule.get("equal", [])}
    assert "slo" in equal_labels, "inhibition must equal on 'slo' label"

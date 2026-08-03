# Runbook — Wheel Gate: Scorecard Missing Elevated

## Summary

The wheel gate is refusing publishes with the
`scorecard_missing` reason at a sustained non-zero rate for six
hours. This is **not** a runtime outage — the gate is working exactly
as designed. It is, however, a governance signal: connector authors
are trying to publish wheels that outrun their eval-harness scorecards,
which usually means either (a) the eval harness is broken so they
can't cut a scorecard, or (b) a new team hasn't yet learned that
graduation is a prerequisite.

## Symptoms

- Ticket opened by `WheelGateScorecardMissingElevated`.
- `sli:wheel_gate:scorecard_missing_rate_6h > 0` for six hours.
- Correlated 409s on `POST /v1/packages` with
  `detail` containing "no approved graduation" or "highest approved
  graduation is only …".
- No corresponding `graduation.proposed` rows in the audit log for
  the affected `(package, capability)` pair (the operator is trying
  to skip the harness entirely, not just fail its gates).

## First check

1. Break down `cf_wheel_gate_rejections_total{reason="scorecard_missing"}`
   by `package`. One noisy package is a training issue; broad spread
   points at an eval-harness outage.
2. Look at the eval-harness dashboard — is
   `services/eval-harness` returning scorecards at the usual rate?
   If harness runs are failing, connectors have no way to propose a
   graduation, so they may fall back to trying a direct publish.
3. Check for a recent deploy of `assert_manifest_matches_graduations`
   — a regression that reads the wrong `(package, capability)` from
   the manifest would look identical to a governance smell.

## Mitigation

- **Training / awareness** (single package, single author) — reach
  out to the connector owner with pointers to
  `docs/wave-graduation.md` (or the Phase 14 exit-criterion tests
  under `tests/test_phase14_exit_criteria.py` for a working example).
  Do **not** silence the wheel gate.
- **Eval harness outage** (broad spread) — page the eval-harness
  on-call. The wheel gate does not have a bypass; harness must come
  back before promotions can resume.
- **Manifest-parse regression** (rejections on packages that *do*
  have approved graduations) — read the failure detail; if it names
  a capability whose graduation record shows APPROVED in the DB,
  file a bug against `graduation.assert_manifest_matches_graduations`
  and consider rolling back the last control-plane deploy.

## References

- Wave-graduation workflow (Phase 14) —
  `docs/planning/phased_implementation.md`, section "Phase 14".
- Wheel gate code —
  `services/control-plane-api/src/control_plane_api/graduation.py`
  (`assert_manifest_matches_graduations`).
- Exit-criterion test (canonical example) —
  `tests/test_phase14_exit_criteria.py`.
- Alerting rule — `deploy/prometheus/alerting_rules.yml`
  (`cf_slo_alerts_wheel_gate_pressure`).

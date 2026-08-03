# Run success — fast burn

## Summary
`RunSuccessBudgetBurnFast` fires when non-external run failures burn
2% of the 30-day success budget in one hour. `outcome="external"` (rate
limits, transient target-system failures) is excluded so this alert
only points at platform faults.

## Symptoms
- Runs fail with `terminal_error` in `cf_run_outcomes_total`.
- DLQ grows.

## First check
`sum(rate(cf_run_outcomes_total{outcome="error"}[5m])) by (connector, capability)`
to identify the connector(s) contributing to the burn.

## Diagnosis
1. Check the DLQ for representative failure payloads.
2. Trace a failing run through the tracing backend; look for the
   first span that closes with an error.
3. Distinguish platform faults (plugin loader errors, checkpoint
   store 500s) from connector-code bugs.

## Mitigation
- If one connector dominates, pause its deployments and route new
  runs elsewhere.
- Roll back the connector version to the previous published one.

## Rollback
Use `POST /v1/packages/{name}/versions/{version}/lifecycle` to
transition the offending version to `DEPRECATED`; new deployments will
receive a `Deprecation: true` header while the fix ships.

## References
- SLO: `run_success_rate`, target 99.5%.
- Recording rule: `sli:run_success:error_ratio_1h`.
- Related runbooks: `run-success-medium-burn.md`, `run-success-slow-burn.md`, `dlq-drain.md`.

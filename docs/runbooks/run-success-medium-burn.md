# Run success — medium burn

## Summary
`RunSuccessBudgetBurnMedium` fires when non-external run failures burn
5% of the 30-day success budget in six hours. This is a sustained
regression.

## Symptoms
- Elevated `terminal_error` outcomes; on-call has not paged in the
  last hour but the trend is bad.

## First check
Compare 6h and 30m error ratios. A 30m spike on top of a 6h burn is a
worsening incident; a 6h burn with a quiet 30m window is a resolving
one that will auto-close.

## Diagnosis
1. Pull the top five (connector, capability, error_type) tuples from
   the DLQ over the last 6h.
2. Correlate with recent connector-version rollouts.
3. If one tenant dominates, check their quota — an over-configured
   tenant can generate error load that others don't.

## Mitigation
- Deprecate the culprit connector version.
- Lower the tenant quota via
  `PUT /v1/tenants/{tenant_id}/quota` if a single tenant is causing
  the burn.

## Rollback
Reverse the lifecycle transition or quota change once mitigated.

## References
- SLO: `run_success_rate`, target 99.5%.
- Recording rule: `sli:run_success:error_ratio_6h`.

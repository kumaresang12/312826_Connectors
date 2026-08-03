# Run success — slow burn

## Summary
`RunSuccessBudgetBurnSlow` fires when non-external run failures have
burned 10% of the 30-day success budget over three days. This is a
ticket, not a page.

## Symptoms
- No user-visible incident; failure rate is elevated but small.

## First check
Group `cf_run_outcomes_total{outcome="error"}` by `connector` over
three days. Look for one or two connectors dominating.

## Diagnosis
1. Distinguish "known-flaky-external-target" from real errors.
2. If the same run keeps failing (idempotency key repeats in the
   DLQ), file a bug against that connector's owner.

## Mitigation
- File a follow-up ticket. If the trend worsens, escalate to
  medium-burn playbook.

## Rollback
Not applicable.

## References
- SLO: `run_success_rate`, target 99.5%.
- Recording rule: `sli:run_success:error_ratio_3d`.

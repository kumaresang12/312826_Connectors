# Control-plane availability — slow burn

## Summary
`ControlPlaneAvailabilityBudgetBurnSlow` fires when the control-plane
API has consumed 10% of its 30-day error budget over three days. This
is a ticket, not a page: work during business hours.

## Symptoms
- No user-visible incident; error rate is elevated but low.
- 3d error ratio > 0.001.

## First check
Pull the top five (route, status) pairs by rate over the last 3 days.

## Diagnosis
1. Distinguish infrastructure noise (probe failures, cross-AZ retries)
   from real user-visible errors.
2. Look for a slow regression — a spec change, a schema migration,
   or an environmental drift.

## Mitigation
- File a follow-up ticket referencing this alert.
- If the trend is worsening, promote to a fast-burn playbook by
  temporarily lowering the fast-burn threshold and paging.

## Rollback
Not applicable.

## References
- SLO: `control_plane_api_availability`, target 99.9%.
- Recording rule: `sli:control_plane_api_availability:error_ratio_3d`.

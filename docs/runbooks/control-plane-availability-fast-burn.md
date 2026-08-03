# Control-plane availability — fast burn

## Summary
`ControlPlaneAvailabilityBudgetBurnFast` fires when the control-plane
API is burning 2% of its 30-day error budget in one hour. At this rate,
the entire budget is consumed in ~50 hours.

## Symptoms
- API clients see 5xx bursts on writes and reads.
- Northbound REST dispatch may fail its first attempt.

## First check
Look at `cf_http_requests_total{service="control-plane-api", status=~"5.."}`
grouped by `route` and `status`. If a single route dominates, it is
the failing dependency (repository, OPA, artifact store, event bus).

## Diagnosis
1. Compare the route mix pre-burn vs now: a shift usually points at
   one dependency (SQL migration, OPA policy push, artifact-store
   pod eviction).
2. Check `readyz` on every replica.
3. Correlate with recent deploys — look for a commit that landed
   within the last 30 minutes.

## Mitigation
- Roll back the most recent deploy that landed within the burn window.
- If the failure localises to a dependency, put the control plane in
  read-only mode via feature flag `CF_CONTROL_READ_ONLY=1` and page
  the dependency owner.

## Rollback
`kubectl rollout undo deployment/control-plane-api` reverses the
rollout; the previous ReplicaSet is retained for 10 revisions.

## References
- SLO: `control_plane_api_availability`, target 99.9%.
- Recording rule: `sli:control_plane_api_availability:error_ratio_1h`.
- Related runbooks: `control-plane-availability-medium-burn.md`,
  `control-plane-availability-slow-burn.md`.

# Control-plane availability — medium burn

## Summary
`ControlPlaneAvailabilityBudgetBurnMedium` fires when the control-plane
API is burning 5% of its 30-day error budget in six hours. This is
sustained failure, not a spike.

## Symptoms
- Elevated 5xx rate visible in `sli:control_plane_api_availability:error_ratio_6h`.
- Users file tickets about intermittent write failures.

## First check
Compare the 6h and 30m error ratios. If they are both above threshold
the burn is sustained; if only 6h is above, the incident already
mitigated and the alert will resolve.

## Diagnosis
1. Break down error-ratio by `route` for the last 6h.
2. Check dependency health: repository connection pool, OPA availability,
   Vault reachability.
3. Look for a slow leak (memory, connections) in the API pods.

## Mitigation
- Scale the API deployment up by 50% to absorb load while root-causing.
- If the failing route is non-critical, disable it via feature flag.
- Snapshot metrics and traces for the incident review.

## Rollback
None per se — mitigation is additive (scale up). If you swap in a
feature flag, revert once the underlying fix ships.

## References
- SLO: `control_plane_api_availability`, target 99.9%.
- Recording rule: `sli:control_plane_api_availability:error_ratio_6h`.
- Related runbooks: `control-plane-availability-fast-burn.md`,
  `control-plane-availability-slow-burn.md`.

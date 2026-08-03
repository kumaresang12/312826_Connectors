# Quota exhausted

## Summary
A tenant is hitting `SchedulerRateLimited` more often than expected.
Runs are still safe (they get a retry-after hint) but the tenant is
throttled.

## Symptoms
- Northbound dispatch returns 429 with `Retry-After` set.
- Tenant support ticket about "slow runs."

## First check
`sum(rate(cf_scheduler_quota_tokens{tenant="<t>"}[5m]))` and
`cf_scheduler_quota_capacity{tenant="<t>"}`. Tokens hovering near 0
means sustained saturation.

## Diagnosis
1. Confirm the tenant is running at their configured rate, not
   above.
2. Compare configured `capacity` and `refill_rate` from
   `GET /v1/tenants/{tenant_id}/quota` against the tenant's plan.

## Mitigation
- `PUT /v1/tenants/{tenant_id}/quota` with a higher `capacity` /
  `refill_rate`, matching the tenant's plan.
- Audit trail is appended automatically via `quota.set`.

## Rollback
`PUT` the previous values back, or `DELETE /v1/tenants/{tenant_id}/quota`
to fall back to the scheduler-wide defaults.

## References
- Router: `services/control-plane-api/src/control_plane_api/routers/quotas.py`.
- Metrics: `cf_scheduler_quota_tokens`, `cf_scheduler_quota_capacity`.

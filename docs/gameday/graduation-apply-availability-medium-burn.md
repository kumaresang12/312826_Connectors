---
alert: GraduationApplyAvailabilityBudgetBurnMedium
slo: graduation_apply_availability
runbook: docs/runbooks/graduation-apply-availability-medium-burn.md
---

# Graduation apply availability — medium burn

## Preconditions
- Same as the fast-burn exercise, but the load generator must have
  been running for at least six hours.
- Fast-burn alert clear.

## Injection
Inject a **1% synthetic 5xx rate** against the graduation router for
30 minutes:

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.01 \
    -n grad-med graduation-router
```

## Expected alert(s)
- `GraduationApplyAvailabilityBudgetBurnMedium` fires 15–20 minutes in.
- Fast-burn does not fire (1% is below its 1.44% threshold).

## Expected runbook step
From `docs/runbooks/graduation-apply-availability-medium-burn.md`:

> Confirm the store is Postgres-backed (`CF_CONTROL_DATABASE_URL` is
> set on the pod) and check `pg_stat_activity` for long-running
> transactions on `graduation_records`.

Confirm the responder verifies the Postgres backend is live and
inspects the connection pool.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n grad-med graduation-router
```

Verify:
- The alert resolves within 20 minutes.
- Baseline `apply` p95 returns to < 200 ms.

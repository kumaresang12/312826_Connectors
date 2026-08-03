---
alert: GraduationApplyAvailabilityBudgetBurnSlow
slo: graduation_apply_availability
runbook: docs/runbooks/graduation-apply-availability-slow-burn.md
---

# Graduation apply availability — slow burn

## Preconditions
- Baseline graduation traffic for at least three days.
- Fast-burn and medium-burn alerts clear.

## Injection
Inject a **0.15% 5xx rate** for 60 minutes:

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.0015 \
    -n grad-slow graduation-router
```

## Expected alert(s)
- `GraduationApplyAvailabilityBudgetBurnSlow` fires 60–90 minutes in.
- Neither faster-burn alert fires.

## Expected runbook step
From `docs/runbooks/graduation-apply-availability-slow-burn.md`:

> This is a ticket-severity alert. File a task under the governance
> workstream backlog with the failing route and last 72 h of
> `graduation.applied` audit entries attached.

Confirm the responder opens a ticket rather than paging.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n grad-slow graduation-router
```

Verify:
- The alert resolves within 90 minutes.
- The `graduation.rejected` audit-record rate has not diverged from
  its 30-day baseline (a slow-burn alert on the write path should
  not silently be turning approvals into rejections).

---
alert: ControlPlaneAvailabilityBudgetBurnSlow
slo: control_plane_api_availability
runbook: docs/runbooks/control-plane-availability-slow-burn.md
---

# Control-plane availability — slow burn

## Preconditions
- Baseline traffic running for **at least three days** so the 3d
  window has data. This exercise is best scheduled during a routine
  soak-test period; do not fabricate three days of history.
- Both fast-burn and medium-burn alerts must be clear before starting.

## Injection
Inject a **0.15% synthetic 5xx rate** for 60 minutes. This is
deliberately low: the slow-burn signal only fires when a low-grade
fault has been present long enough to erode the 30-day budget.

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.0015 \
    -n slow-burn control-plane
```

Because the alert's `for` is one hour and the 3d window integrates
slowly, this exercise runs long — plan for a 2-hour block.

## Expected alert(s)
- `ControlPlaneAvailabilityBudgetBurnSlow` fires between 60 and 90
  minutes after injection.
- Neither the fast-burn nor medium-burn alert fires (0.15% is below
  both thresholds).

## Expected runbook step
From `docs/runbooks/control-plane-availability-slow-burn.md`:

> Open a ticket, not a page — this is a ticket-severity alert.
> Investigate the top failing route over the last 24 h.

Confirm the responder correctly *does not* page anyone and instead
files a follow-up under the platform-plane backlog.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n slow-burn control-plane
```

Verify:
- The alert resolves within 90 minutes (the 3d window is slow by
  design; do not consider "still firing 10 minutes later" a failure).
- The budget-consumed gauge on the Grafana dashboard trends flat
  after recovery.

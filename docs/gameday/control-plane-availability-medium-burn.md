---
alert: ControlPlaneAvailabilityBudgetBurnMedium
slo: control_plane_api_availability
runbook: docs/runbooks/control-plane-availability-medium-burn.md
---

# Control-plane availability — medium burn

## Preconditions
- Same as `control-plane-availability-fast-burn.md`, but drive baseline
  traffic for at least six hours so the 6h window has data.
- Ensure the fast-burn alert cleared before starting this exercise —
  otherwise you'll be reading noise into the medium-burn signal.

## Injection
Inject a **1% synthetic 5xx rate** into `POST /v1/packages` for 30
minutes (the sustained rate that trips the 6h/30m windows without
triggering the fast-burn one-hour window):

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.01 \
    -n medium-burn control-plane
```

Leave it running until the alert fires.

## Expected alert(s)
- `ControlPlaneAvailabilityBudgetBurnMedium` fires within **20 minutes**
  (the 15-minute `for` plus one scrape).
- `ControlPlaneAvailabilityBudgetBurnFast` must **not** fire — 1% is
  well below its 0.0144 threshold.

## Expected runbook step
From `docs/runbooks/control-plane-availability-medium-burn.md`:

> Investigate the top failing route and correlate against the last 6 h
> of change events.

Execute a `kubectl -n cf-control describe pod` and `helm history` pass
and confirm the responder identifies the toxic as the change event
within 10 minutes.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n medium-burn control-plane
```

Verify:
- `sli:control_plane_api_availability:error_ratio_6h` starts trending
  down within one scrape.
- The alert transitions to `resolved` within 20 minutes (windows are
  long here — this is expected).

---
alert: ControlPlaneAvailabilityBudgetBurnFast
slo: control_plane_api_availability
runbook: docs/runbooks/control-plane-availability-fast-burn.md
---

# Control-plane availability — fast burn

## Preconditions
- A control-plane API deployment reachable at `$CF_CONTROL_PLANE_URL`
  with the Prometheus scrape target healthy for at least one hour
  (so the 1h error-ratio window has data).
- Load generator issuing at least 30 rps against `POST /v1/packages`
  and `GET /v1/packages/*` mixed 30/70 (baseline traffic).
- `kubectl` context pointed at the target cluster; the responder holds
  the `platform-oncall` role.

## Injection
Inject a 3% synthetic 5xx rate into the write path for 5 minutes.
Prefer the toxiproxy sidecar already deployed in staging:

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t reject_connection -a rate=0.03 control-plane
```

If toxiproxy is not available, kill one of the three control-plane pods
in a rolling loop:

```
while true; do
  kubectl -n cf-control delete pod \
    "$(kubectl -n cf-control get pod -l app=control-plane -o name | shuf -n1)" \
    --grace-period=0 --force
  sleep 45
done
```

## Expected alert(s)
- `ControlPlaneAvailabilityBudgetBurnFast` fires within **2 minutes**
  of the burn window's start (matches its `for: 2m`).
- The `ControlPlaneAvailabilityBudgetBurnMedium` alert must **not** fire
  during the first 15 minutes — its `for` clock has not elapsed.

## Expected runbook step
From `docs/runbooks/control-plane-availability-fast-burn.md`:

> Roll back the most recent deploy that landed within the burn window.

Perform the equivalent action here (stop toxiproxy toxic / stop the
pod-kill loop) and confirm the 1h error ratio drops below the 0.0144
threshold on the next Prometheus scrape.

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n <toxic-name> control-plane
```

Verify:
- `sli:control_plane_api_availability:error_ratio_1h < 0.001` within
  two scrape intervals.
- The alert transitions to `resolved` within 5 minutes.
- No stray `Force`-killed pods remain (`kubectl -n cf-control get pods`).

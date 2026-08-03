---
alert: ControlPlaneLatencyHigh
slo: control_plane_api_latency
runbook: docs/runbooks/control-plane-latency.md
---

# Control-plane API latency

## Preconditions
- Control plane reachable at `$CF_CONTROL_PLANE_URL`; baseline latency
  p95 < 100 ms as observed on the Grafana dashboard for the previous
  hour.
- Toxiproxy sidecar in front of the Postgres endpoint (the primary
  latency dependency for the control plane).

## Injection
Add a fixed 400 ms delay between the control plane and Postgres for
10 minutes. This is well above the alert's p95 threshold (250 ms) so
every request pays the tax:

```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic add -t latency -a latency=400 \
    -n cp-lat postgres-primary
```

## Expected alert(s)
- `ControlPlaneLatencyHigh` fires within its `for` window (typically
  5–10 minutes).
- No availability alert fires — requests succeed, they just take
  longer.

## Expected runbook step
From `docs/runbooks/control-plane-latency.md`:

> Check the SQL layer first: `pg_stat_activity` and the connection
> pool saturation gauge.

Confirm the responder correctly identifies the Postgres hop as the
culprit and does **not** roll back the control-plane deploy (which
would not help here).

## Recovery
```
kubectl exec -n cf-control deploy/toxiproxy -- \
  toxiproxy-cli toxic remove -n cp-lat postgres-primary
```

Verify:
- p95 returns to baseline within one scrape.
- The alert resolves within 5 minutes.

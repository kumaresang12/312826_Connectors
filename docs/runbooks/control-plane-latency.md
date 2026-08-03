# Control-plane latency

## Summary
`ControlPlaneLatencyHigh` fires when the control-plane API's p99 is
above 300 ms for both 5m and 1h windows sustained for 10 minutes.

## Symptoms
- UI feels sluggish; northbound REST callers hit their own timeouts.
- p99 latency is up but error rate can be normal.

## First check
`histogram_quantile(0.99, sum by (le,route)(rate(cf_http_request_duration_seconds_bucket[5m])))`
grouped by route. Isolate the slow route.

## Diagnosis
1. Repository query latency: check SQL pool saturation and slow-query
   log for the culprit route.
2. OPA request latency: OPA can hang on cold policy compilation after
   a bundle push.
3. Artifact store: multipart uploads dominate p99 during publish
   bursts.

## Mitigation
- Scale up the deployment while root-causing.
- If a single route dominates, rate-limit it via the ingress until
  the underlying issue is fixed.

## Rollback
None; scaling is additive.

## References
- SLO: `control_plane_api_latency`, target p99 < 300 ms.
- Recording rules: `sli:control_plane_api_latency:p99_5m`, `sli:control_plane_api_latency:p99_1h`.

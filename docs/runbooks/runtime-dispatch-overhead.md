# Runtime dispatch overhead

## Summary
`RuntimeDispatchOverheadHigh` fires when the p99 of
`cf_dispatch_overhead_seconds` is above 50 ms for both 5m and 1h
windows sustained for 10 minutes. This is a runtime-plane problem, not
a connector problem: the connectors haven't started running yet when
this is measured.

## Symptoms
- Runs take longer end-to-end than expected but per-capability latency
  looks fine.
- Scheduler and worker throughput drops.

## First check
Break dispatch overhead down by `connector` and `capability`. If the
overhead is uniform across connectors, the fault is in the bus or the
worker pool; if it is one connector, the plugin loader is slow for
that connector.

## Diagnosis
1. Kafka broker latency: check broker health and `cf_kafka_consumer_lag`
   for the worker group.
2. Worker cold start: if HPA/KEDA just scaled up, new pods may still
   be cold. Look for `restart_count` > 0 on the worker deployment.
3. Plugin loader: an entry-point resolution that hits the network
   (private index) can dominate dispatch overhead.

## Mitigation
- Pre-warm workers by bumping `minReplicaCount` in the KEDA
  ScaledObject.
- Move any private-index dependency onto the base image.

## Rollback
Reset `minReplicaCount` once the burn resolves.

## References
- SLO: `runtime_dispatch_overhead`, target p99 < 50 ms.
- Recording rules: `sli:runtime_dispatch_overhead:p99_5m`, `sli:runtime_dispatch_overhead:p99_1h`.
- KEDA: `deploy/keda/runtime-worker.scaledobject.yaml`.

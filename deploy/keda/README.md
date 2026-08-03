# KEDA autoscaling manifests

This directory holds the `ScaledObject` custom resources KEDA uses to
scale the connector-framework runtime deployments based on the metrics
exported by `libs/cf-telemetry`.

## Files

| File | Target | Signal |
| --- | --- | --- |
| `runtime-worker.scaledobject.yaml` | `Deployment/runtime-worker` | Sum of `cf_kafka_consumer_lag` for the worker's consumer group. |

Additional scalers land here as they graduate from `docs/runbooks/`.

## How the signal reaches KEDA

1. `runtime_worker.kafka.KafkaSource.stream()` calls `record_lag()`
   after every successful commit; it reads `highwater(tp) - position(tp)`
   for each assigned topic-partition and sets
   `cf_kafka_consumer_lag{service="runtime-worker", group, topic, partition}`.
2. The worker's `/metrics` endpoint (installed by `install_asgi_middleware`)
   exposes the gauge to a Prometheus scrape.
3. KEDA's Prometheus trigger polls the shared Prometheus at
   `pollingInterval` seconds and compares the query result against
   `threshold` * currentReplicas.
4. KEDA rewrites the deployment's HPA to scale between
   `minReplicaCount` and `maxReplicaCount`.

## Testing

The `tests/test_keda_manifests.py` suite parses each file with PyYAML
and asserts the essential invariants (target ref, replica bounds,
Prometheus trigger, metric name and threshold shape) so a bad override
fails CI before it reaches a cluster.

## Overrides

Downstream environments override the Prometheus address, namespace, and
threshold in a kustomize overlay. The shape asserted here is the
platform contract, not the tuning.

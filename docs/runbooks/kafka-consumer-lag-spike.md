# Kafka consumer lag spike

## Summary
`cf_kafka_consumer_lag` has crossed the KEDA threshold and the worker
deployment is not scaling out fast enough (or has hit `maxReplicaCount`).

## Symptoms
- End-to-end run latency is up.
- KEDA `ScaledObject` shows current replicas at max.

## First check
`sum(cf_kafka_consumer_lag{service="runtime-worker"}) by (topic)`
to identify the topic with the largest backlog.

## Diagnosis
1. Confirm consumers are healthy: look for restart loops or crash
   reasons on the worker pods.
2. Check broker health — a partition without a leader will produce
   monotonically growing lag with no consumer error.

## Mitigation
- Raise `maxReplicaCount` temporarily.
- Increase partition count on the topic (irreversible without a
  data migration; do this only if the workload is durably higher).

## Rollback
Reset `maxReplicaCount` once lag returns to baseline.

## References
- KEDA: `deploy/keda/runtime-worker.scaledobject.yaml`.
- Metric: `cf_kafka_consumer_lag`.

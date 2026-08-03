# JetStream migration

## Summary
Cut a connector's event backbone from Kafka to NATS JetStream. Phase 7
of the roadmap introduces `libs/cf-bus`, so both backends live behind
the same abstraction; migration is a per-connector deploy-time flag
(`CF_WORKER_BUS_BACKEND=nats`) plus a stream-provisioning step. Kafka
stays available as a rollback target for one full quarter after every
connector has cut over.

## Symptoms
- A connector's runtime worker is still publishing to
  `cf.runs.<connector>` on Kafka after the migration window opens.
- `cf_bus_publish_total{backend="kafka",connector="<name>"}` is
  non-zero for a connector that appears in the "cutover done" list.
- Dual-publish window: `cf_bus_publish_total{backend="nats"}` and
  `{backend="kafka"}` both non-zero for the same connector for longer
  than the planned overlap.

## First check
1. Confirm the JetStream streams exist for the connector:
   ```bash
   nats stream info CONN_$(echo <connector> | tr '[:lower:]-' '[:upper:]_')
   nats stream info CONN_$(echo <connector> | tr '[:lower:]-' '[:upper:]_')_DLQ
   ```
   If either is missing, run the provisioner (see Mitigation).
2. Inspect the runtime worker's environment:
   ```bash
   kubectl -n cf-runtime get deploy runtime-worker-<connector> -o yaml \
     | grep -A2 CF_WORKER_BUS_BACKEND
   ```
   The value must be `nats` after the cutover.

## Diagnosis
Migration is deterministic; a stuck cutover is almost always one of
three things:

1. **Streams not provisioned.** `add_stream` was never called for this
   connector, so JetStream rejects publishes. Symptom: `cf_bus_publish_total`
   stays flat on the NATS side, worker logs show `no responders`.
2. **Feature flag not rolled.** The deployment still has
   `CF_WORKER_BUS_BACKEND=kafka`. Symptom: NATS publishes never start.
3. **Consumers lagged behind cutover.** DLQ-replay and scheduler are
   still on Kafka while workers moved to NATS. Symptom: DLQ pileup on
   the Kafka side, empty JetStream DLQ.

## Mitigation
1. **Provision the streams** (idempotent — safe to re-run):
   ```python
   from cf_bus import connector_streams, provision
   import nats

   nc = await nats.connect("nats://nats-0:4222")
   js = nc.jetstream()
   pair = connector_streams("<connector>")
   await provision(js, pair.all())
   ```
   Or apply the equivalent `nats` CLI declarative config from
   `deploy/nats/streams/<connector>.yaml` (checked in per connector).

2. **Flip the flag** on every plane that participates:
   ```
   CF_WORKER_BUS_BACKEND=nats
   CF_SCHEDULER_BUS_BACKEND=nats
   CF_WORKER_NATS_SERVERS=nats://nats-0:4222,nats://nats-1:4222
   CF_SCHEDULER_NATS_SERVERS=nats://nats-0:4222,nats://nats-1:4222
   ```
   Roll the runtime worker, then the scheduler, then dlq-replay. This
   ordering avoids a window where results have nowhere to land.

3. **Dual-publish check.** For the overlap window, publishers should
   emit to both backends. If the metric shows only one side, the
   dual-publish shim isn't loaded — re-check the deployment manifest.

4. **Cutover done.** After 48 h of green telemetry on JetStream, set
   `CF_..._BUS_BACKEND=nats` without dual-publish and observe for
   another 24 h.

## Rollback
Flip `CF_WORKER_BUS_BACKEND` (and the scheduler + dlq-replay counterparts)
back to `kafka`. The Kafka topics are never torn down during migration,
so a rollback is a plain rolling restart. Provisioned JetStream streams
can be left in place — they cost storage but nothing else.

## References
- `libs/cf-bus/src/cf_bus/layout.py` — stream shape (retention, dedup
  window, per-connector naming).
- `libs/cf-bus/src/cf_bus/nats_backend.py` — publish/subscribe wire.
- `services/runtime-worker/src/runtime_worker/bus_factory.py` — feature
  flag wiring.
- `docs/planning/phased_implementation.md` §Phase 7 — full migration objective
  and exit criteria.
- Related runbooks: `dlq-drain.md`, `kafka-consumer-lag-spike.md`.

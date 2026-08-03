# cf-bus

Pluggable async event-bus abstraction landed in **Phase 7** of the
connector framework roadmap.

Two backends are shipped:

- `AiokafkaBus` — a thin wrapper over the existing `aiokafka`-backed
  wire (`cf.runs.{connector}`, `cf.results.{connector}`,
  `cf.dlq.{connector}`) that the runtime-worker has used since Phase 2.
- `NatsJetStreamBus` — a `nats-py` client that publishes to per-connector
  JetStream streams (`CONN_{connector}` with subjects `conn.{connector}.>`)
  with `Nats-Msg-Id` deduplication and per-subject ordering, matching
  §0 of `docs/connectors-requirement/connector_build_requirements.md`.

Both backends implement the same `Bus` protocol. An `InMemoryBus` is
provided for tests and for local development; it is the default the
conformance suite always runs against.

## Backend selection

Callers pick a backend at construction time. In services, the
`CF_BUS_BACKEND` environment variable (`memory` | `kafka` | `nats`)
controls the wiring, defaulting to `kafka` so nothing regresses from
the Phase 2/3 baseline. Setting it to `nats` opts the deployment into
the JetStream backbone.

## Stream layout (JetStream)

`cf_bus.layout` describes the streams a JetStream-backed deployment
provisions and includes an idempotent `provision(...)` helper:

- One `CONN_{connector}` stream per connector, subjects
  `conn.{connector}.>`, retention `interest`, dedup window 2 min.
- One `CONN_{connector}_DLQ` stream per connector, subject
  `conn.{connector}.dlq`, retention 14 days.

See `docs/runbooks/jetstream-migration.md` for the cutover playbook.

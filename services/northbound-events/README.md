# northbound-events

The tenant-facing event plane. Everything a tenant can observe
asynchronously — whether it originated inside the platform or at a
vendor — becomes an `EventEnvelope` on `cf.events.{tenant}.{connector}`
here. Ships a reference idempotent consumer alongside.

Two producers feed it, and a tenant topic carries both:

- **Outbound run outcomes**, via the results bridge below. Runtime
  workers publish to internal `cf.results.*` / `cf.dlq.*` topics; the
  bridge translates those into envelopes.
- **Inbound vendor events**, via `southbound-events`, which calls the
  publish endpoint directly.

## Surfaces

- `POST /v1/events/publish` — internal. Called by `southbound-events`
  for inbound vendor events. Enforces `Idempotency-Key` semantics via
  the bus's seen-store.
- `GET /v1/events/health` — readiness probe. Reports the bus in use and
  whether the results bridge is running.

## The results bridge

Runtime results are internal: `cf.results.{connector}` carries `ok` and
`retryable_error`, `cf.dlq.{connector}` carries `terminal_error` wrapped
with the original request. Tenants must not couple to either. The bridge
consumes both by topic pattern and maps each outcome onto an envelope,
so a tenant hears about their own runs finishing on the same topic their
vendor events arrive on.

```
CF_EVENTS_RESULTS_BRIDGE_ENABLED=true          # default
CF_EVENTS_RESULTS_GROUP_ID=cf-events-results-bridge
```

It needs a broker and is inert without one. Two details worth knowing:

- The dedupe key is `run:{run_id}:{attempts}`, not `run:{run_id}`. The
  retry orchestrator re-enqueues a failed run under its *original*
  `run_id`, so keying on the id alone would collapse the eventual
  success into the earlier failure and the tenant would only ever hear
  that their sync broke.
- It starts from `latest`. On first boot it does not replay whatever
  history is already sitting in the results topics as though it were
  news.

## Buses

Which bus you get is decided by one setting:

```
CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS=kafka:9092
```

- `AiokafkaEventBus` — selected when the above is set. Partitions by
  `(tenant_id, connection_id)` so per-connection order is preserved.
- `InMemoryEventBus` — the fallback. Deterministic and dependency-free,
  which makes it right for tests and a single-process demo and wrong
  for anything else: envelopes are visible only to subscribers inside
  this process and are lost on restart. Publish still returns 202, so
  the only signal is the startup warning and the bus name reported by
  `GET /v1/events/health`. Check that endpoint if events seem to
  vanish.

## Consumers

`IdempotentConsumer` wraps an `EventBus` subscription and dedupes on
`envelope.idempotency_key` via a pluggable `SeenStore`. The bundled
`InMemorySeenStore` is enough for tests and single-process demos; the
Protocol accepts a Redis- or DB-backed implementation for production.

Two subscription shapes:

- `run(...)` — one `(tenant, connector)` topic. What a tenant consuming
  its own events wants.
- `run_all(...)` — every tenant and connector, via a topic-pattern
  subscription that picks up new tenants without a restart. What
  platform-side fan-out (northbound-webhooks) uses.

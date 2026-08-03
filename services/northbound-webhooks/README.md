# northbound-webhooks

Outbound webhook delivery for tenants who prefer HTTP push over Kafka
consumption. Consumes `EventEnvelope` records from `northbound-events`
and delivers each to every matching subscription, with:

- **HMAC-SHA256 signatures** in the `X-CF-Signature` header, computed
  over `f"{timestamp}.{body}"` so both replay and body tampering are
  detected (Stripe-style scheme).
- **Timestamp header** `X-CF-Timestamp` — subscribers reject deliveries
  outside a configurable clock-skew window.
- **Envelope-id header** `X-CF-Event-Id` for idempotent handling on
  the receiver.
- **Retries with exponential backoff + jitter** on any non-2xx or
  transport error, up to a configurable ceiling.
- **Dead-letter queue** — any delivery still failing after the ceiling
  is handed to a pluggable `DeadLetterSink`. The bundled
  `InMemoryDeadLetterSink` is enough for tests and single-process demos.

## Surfaces

- `POST /v1/webhooks/subscriptions` — register a subscription for
  `(tenant, connector, capability?)`.
- `GET  /v1/webhooks/subscriptions` — list subscriptions.
- `DELETE /v1/webhooks/subscriptions/{id}` — remove a subscription.
- `GET  /v1/webhooks/dead-letter` — inspect DLQ entries (admin only).
- `GET  /v1/webhooks/health` — readiness probe.

## Running the delivery loop

The service is two things in one container: the admin API above, and a
consumer that subscribes to every tenant's event topic and feeds each
envelope to the delivery worker. The consumer only starts when a broker
is configured:

```
CF_WEBHOOKS_KAFKA_BOOTSTRAP_SERVERS=kafka:9092
CF_WEBHOOKS_DELIVERY_GROUP_ID=cf-webhook-delivery   # optional
```

Leave the bootstrap servers unset and you get the admin API alone —
subscriptions can be created and listed but nothing will ever be
delivered, because there is no cross-process bus to read from. That
state is reported as `delivery_consumer: false` by the health endpoint
rather than being left to inference from silence.

The subscription is pattern-based (`^cf\.events\..+`), so onboarding a
new tenant does not need a consumer restart. All replicas share one
consumer group, so each envelope is delivered by exactly one of them.

A subscription matches on `(tenant, connector, capability?)` regardless
of which direction the event came from, so one subscription covers both
what the tenant's own runs produce and what their vendor pushes at us.
Distinguish them by payload if you need to: a run outcome carries
`run_id` and `status`, an inbound vendor event carries the vendor's own
body.

## Delivery semantics

At-least-once — the same envelope may reach a subscriber more than
once under transport flakes. Receivers must dedupe on the
`X-CF-Event-Id` header (which equals `envelope.id`). This matches the
platform-wide contract set in Phase 2.

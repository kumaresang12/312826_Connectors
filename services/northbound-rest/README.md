# northbound-rest

Synchronous REST surface for the connector framework.

Two responsibilities:

1. **Action dispatch** — `POST /v1/connections/{connectionId}/actions/{capability}`
   accepts an idempotency-keyed request, admits it through the
   `SchedulerService` (backpressure), and returns a `RunHandle` that
   callers can poll.
2. **Run polling** — `GET /v1/runs/{runId}` returns the current status
   and (when available) the emitted records.

The service is deliberately thin: it holds no connector code and no
persistent metadata. It wraps `scheduler.SchedulerService` and a
`RunRegistry` that tracks in-flight runs.

Errors are always `application/problem+json` bodies via the shared
`ProblemDetail` DTO (RFC 7807-ish).

## Idempotency contract

Every action request MUST carry an `Idempotency-Key` header (128 chars
max). Replays of the same key within the same `(tenant, connection,
capability)` triple return the original run handle — the request body
is not re-executed. This mirrors Stripe's semantics and matches the
`RunRequest.idempotency_key` field the runtime plane already consumes.

## Auth

Auth is externalised to a SPIFFE-terminating gateway; this service
trusts the `X-CF-Principal` header (same convention as the control
plane). Direct exposure to the internet is not supported.

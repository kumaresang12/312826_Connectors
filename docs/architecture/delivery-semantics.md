# Delivery-semantics matrix

This is the authoritative mapping from capability shape to delivery
guarantee. The **platform default is at-least-once** (ADR-0003); the
other semantics are per-capability opt-ins declared in the manifest and
enforced by conformance tests.

## Legend

| Symbol | Meaning                                                              |
| ------ | -------------------------------------------------------------------- |
| `def`  | Default for this capability mode; no manifest opt-in required.       |
| `opt`  | Available if the target supports it AND the manifest declares it.    |
| `—`    | Not offered for this capability mode.                                |

## Matrix

| Capability mode           | At-least-once | Exactly-once | At-most-once | Notes |
| ------------------------- | :-----------: | :----------: | :----------: | ----- |
| `request_response`        | `def`         | `opt`        | `opt`        | Exactly-once requires an idempotent target (upsert by PK, conditional PUT, etc.) plus caller-provided `Idempotency-Key`. |
| `batch` (pull)            | `def`         | `opt`        | —            | Exactly-once requires transactional sink or outbox pattern; checkpoint written in the same transaction as the emit. |
| `stream` (pull)           | `def`         | `opt`        | —            | Exactly-once available only when both source and sink support transactions (e.g. Kafka source + Kafka sink with EOS). |
| `webhook` (push)          | `def`         | —            | `opt`        | Exactly-once is not achievable without cooperation from the sender; at-most-once is offered for genuinely lossy notifications. |

## Trait interactions

| Trait         | Effect on delivery                                                                          |
| ------------- | ------------------------------------------------------------------------------------------- |
| `PAGINATION`  | Neutral. Cursor is folded into the `Checkpoint.token`; retries resume from last cursor.     |
| `CDC`         | At-least-once by default. Exactly-once requires the source to expose transactional LSNs.    |
| `BATCHING`    | Batch boundary is the checkpoint boundary. A partial batch is retried whole; sinks must dedupe. |
| `STREAMING`   | Same rules as `stream` capability mode above.                                               |
| `CHUNKING`    | Per-chunk idempotency required; runtime retries a chunk without redoing prior chunks.       |

## Northbound REST enforcement

The northbound REST plane implements the caller-side half of these
guarantees:

- **Every mutating capability call MUST carry an `Idempotency-Key`
  header** if the capability's `idempotency_required` flag is true.
- The idempotency store is a Postgres table keyed by
  `(tenant, capability, idempotency_key)` with a 24-hour TTL; a repeated
  request within the window returns the recorded result.
- Async runs return `202 Accepted` with a `runId`; `GET /v1/runs/{runId}`
  is the canonical way to observe terminal state. This is orthogonal to
  the delivery semantic — an async at-least-once call still needs an
  idempotent sink.

## Conformance tests

For every published capability, the conformance suite runs:

1. **Duplicate injection.** Deliver the same input twice; assert the
   externally observable state matches a single delivery for
   at-least-once (with idempotent sink) and exactly-once, or matches
   at most one delivery for at-most-once.
2. **Retry after failure.** Kill the worker mid-batch; on restart, the
   run resumes from the last checkpoint and produces the same final
   state as an uninterrupted run.
3. **Manifest match.** The `delivery_semantic` declared in `spec()`
   matches the behaviour observed above; a mismatch fails the build.

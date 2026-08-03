# ADR-0003: At-least-once delivery as the platform default

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture

## Context

Every integration platform has to pick a default delivery semantic.
Exactly-once is what users *want*; at-most-once is what a naive HTTP
call gives you; at-least-once is what a well-designed retry loop with
idempotent sinks gives you.

Exactly-once as a **platform-wide** guarantee requires the platform to
control the sink's write path (transactional producer + consumer, or
two-phase commit into the target). We do not control third-party SaaS
APIs, most databases, or file systems in general. Claiming exactly-once
platform-wide would be a lie for the majority of connectors.

## Decision

- The **default delivery semantic is at-least-once**, with the
  expectation that sinks are idempotent — either naturally (upsert by
  primary key) or via a caller-provided `Idempotency-Key` that the
  connector honours.
- **Exactly-once is a per-capability trait**, declared in the manifest
  and enforced by conformance tests, only for capabilities whose target
  actually supports it (Kafka transactions, database transactions with
  outbox, S3 with conditional writes, etc.).
- **At-most-once** is available only as an explicit, per-capability
  opt-in for use cases where duplicate delivery is worse than loss
  (e.g. best-effort notifications) and is loud in the manifest.

Northbound REST enforces this by requiring an `Idempotency-Key` header
on any mutating capability call and storing a 24-hour idempotency
record keyed by `(tenant, capability, key)`.

## Consequences

- **Pro:** Honest defaults. Users know what they're getting from day one
  and design their sinks accordingly.
- **Pro:** The runtime retry / DLQ / checkpoint machinery has one clear
  contract to satisfy.
- **Con:** Callers must think about idempotency. Mitigation: SDK helpers
  and connector conformance tests assert idempotent behaviour under
  induced duplicate delivery.
- **Con:** Migrating a workflow that assumed exactly-once from a
  legacy platform requires an audit. Mitigation: the delivery-semantics
  matrix (`docs/architecture/delivery-semantics.md`) is part of the migration
  checklist.

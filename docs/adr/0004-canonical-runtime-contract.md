# ADR-0004: Canonical 9-method runtime contract

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture

## Context

Connector platforms live or die by the contract every connector must
implement. Too narrow (just `execute`) and the runtime cannot
introspect, validate, upgrade, or recover safely. Too wide and connector
authors face a wall of boilerplate and give up.

The research report enumerates nine operations that together let the
platform treat connectors uniformly for validation, planning, execution,
recovery, health, upgrade, and teardown — while still allowing
capability-specific behaviour through optional traits.

## Decision

Every connector plugin must implement exactly these **nine lifecycle
methods** on the `ConnectorPlugin` ABC in `cf-sdk`:

1. `spec()` — return the static `ConnectorPackage` manifest (metadata,
   capabilities, config schema, delivery semantics).
2. `validate(config)` — validate a `ConnectionConfig` against the spec
   without touching the target system.
3. `discover(config)` — probe the target and return a discovered
   schema / catalog (tables, endpoints, topics).
4. `plan(config, capability, input)` — build a serialisable
   `ExecutionPlan` (batch sizes, partitions, expected checkpoints).
5. `execute(context, plan)` — perform the work; yields records and
   emits checkpoints; must be idempotent under retry.
6. `checkpoint(context)` — return the current `Checkpoint` (opaque blob
   the runtime persists).
7. `health(config)` — a fast, side-effect-free readiness probe returning
   `HealthReport`.
8. `upgrade(from_version, to_version)` — return an `UpgradePlan`
   describing migrations (config, schema, checkpoint format) required
   to move a live connection to a new package version.
9. `teardown(config)` — release remote resources (webhook registrations,
   temp tables, subscriptions) created by the connector.

**Optional traits** add capability shape via mixin classes:

- `SupportsPagination`, `SupportsCDC`, `SupportsBatching`,
  `SupportsStreaming`, `SupportsChunking`.

A plugin that does not implement a trait must not advertise the
corresponding capability in `spec()`; conformance tests enforce this.

## Consequences

- **Pro:** The runtime, scheduler, and control plane can be written
  against one interface and remain agnostic to what any given connector
  does.
- **Pro:** Upgrade is a first-class operation, not an afterthought — the
  platform can migrate live connections between versions without a
  bespoke tool per connector.
- **Con:** Nine methods is more than the minimum. Mitigation: `cf-sdk`
  provides sensible defaults (`teardown` = no-op, `upgrade` = "no
  migration needed for these versions", `health` = wrap `validate`).
- **Con:** Changing the ABC is a breaking change for every connector.
  Mitigation: this ADR locks v1; additions go through a new ADR and a
  new major version of `cf-sdk`.

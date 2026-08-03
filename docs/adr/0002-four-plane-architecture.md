# ADR-0002: Four-plane architecture split

- **Status:** Accepted
- **Date:** 2025-01-15
- **Deciders:** Platform architecture

## Context

Pinkfish-style connector platforms tend to fuse governance, execution,
schema handling, and API exposure into a single service. This makes v1
fast but couples release cadence, blast radius, and scaling model for
concerns that have very different SLOs:

- Governance changes rarely, must be highly consistent, and is
  read-heavy.
- Execution changes with every connector release, is bursty, and needs
  horizontal scale.
- Schema handling is a slow-moving system of record with strict
  compatibility rules.
- Northbound exposure has to evolve with client protocols (REST, MCP,
  future ones) without dragging the runtime along.

## Decision

The framework is split into **four planes**, each with its own services,
deploy cadence, and failure domain:

1. **Control plane** — governance, catalog, RBAC, policy, secret refs,
   audit. FastAPI + Postgres. Source of truth for what may run.
2. **Runtime plane** — executes connector capabilities against target
   systems. `grpc.aio` workers scheduled by Temporal. Stateless per run;
   checkpoints externalised.
3. **Schema / data plane** — registry-proxied Avro / JSON Schema, lineage
   emission, DLQ topics, canonical event envelope. Owns *shape* of data
   in motion.
4. **Northbound exposure plane** — REST, MCP, and event/stream facades.
   The only planes clients ever talk to; translates external protocol
   into an internal run request.

MCP is a **facade in the northbound plane**, not the runtime itself.
Runtime speaks gRPC to itself and to the scheduler; MCP is generated
from the capability catalog on top.

## Consequences

- **Pro:** Each plane scales, deploys, and fails independently. A
  runtime bug cannot corrupt the catalog; a catalog outage does not
  stop in-flight runs (they hold their config for the run's lifetime).
- **Pro:** Adding a new northbound protocol (e.g. GraphQL) is a new
  service in one plane, not a refactor.
- **Con:** More services, more moving parts, more CI. Justified because
  the alternative is a monolith that we would split anyway once it hits
  the first serious tenant-isolation or blast-radius incident.
- **Con:** Cross-plane changes need coordinated releases. Mitigation:
  contracts (`cf-core`, `cf-proto`) are versioned libraries, and every
  plane consumes them at pinned versions.

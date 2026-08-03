# cf-core

Pydantic v2 contract models used by every plane of the connector
framework. These types are the *only* stable cross-plane vocabulary; any
new field here is an API change.

See ADR-0004 for the runtime contract these models support.

## Contents

- `ConnectorPackage` — static manifest returned by `spec()` and
  serialised as `connector.yaml` inside a wheel.
- `Capability` — one thing a connector can do; carries its own delivery
  semantics and traits.
- `ConnectionConfig` — a tenant-scoped, validated instantiation of a
  connector's config schema.
- `ExecutionPlan` — output of `plan()`, input to `execute()`.
- `Checkpoint` — opaque per-partition progress token.
- `HealthReport` — result of `health()`.
- `RuntimeState` — enumerates in-flight run states.
- `UpgradePlan` — output of `upgrade()`.

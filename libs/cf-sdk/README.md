# cf-sdk (Phase 0 stub)

The developer-facing SDK. In Phase 0 this contains just enough surface
for the 9-method contract to be real and testable:

- `ConnectorPlugin` ABC — the canonical runtime contract (ADR-0004).
- Trait mixins — declared here, unimplemented, so connectors can inherit
  them and conformance tests can `isinstance`-check.
- `RunContext` — carried into `execute()`; a lightweight dataclass in
  Phase 0, filled out in Phase 2 with real tracing, secrets, checkpoints.

Everything else (retry helpers, rate limiting, `httpx` / `asyncpg`
pools, dynamic loader) lands in Phase 2.

# cf-approvals

Approval-plane primitives shared between `services/approvals` (the FastAPI
server that renders Teams Adaptive Cards and records grant/deny decisions)
and the runtime worker (which suspends `Gate.HUMAN` / `Gate.JIT` runs
until it observes a signed approval token).

Nothing in this package talks to a wire by default. Backends
(`ApprovalChannel`, `ApprovalStore`) are protocols with in-memory
implementations; concrete adapters (Teams via MS Graph, Slack, Postgres)
are gated behind optional extras so unit tests stay hermetic.

Phase 11 of `docs/planning/phased_implementation.md`.

# services/approvals

FastAPI service that gates `Gate.HUMAN` / `Gate.JIT` runs behind a
human approval. Renders Teams Adaptive Cards via MS Graph, records
grant/deny decisions in a pluggable :class:`cf_approvals.ApprovalStore`,
and publishes `approval.granted` / `approval.denied` events onto
`cf-bus` so the runtime worker can resume the suspended run.

Phase 11 of `docs/planning/phased_implementation.md`.

## Endpoints

| method | path                                 | purpose                                       |
|--------|--------------------------------------|-----------------------------------------------|
| GET    | `/v1/approvals/health`               | readiness                                     |
| POST   | `/v1/approvals`                      | create a pending approval and dispatch a card |
| GET    | `/v1/approvals/{id}`                 | read current state                            |
| POST   | `/v1/approvals/{id}/decision`        | record grant or deny; emits bus event         |
| POST   | `/v1/approvals/_sweep`               | operator hook to expire past-deadline rows    |

All handlers accept and emit JSON. The signed approval token that the
runtime worker consumes is **never** returned on the HTTP surface: it
travels only on the bus event, so a compromised HTTP client can see
that an approval happened without being able to forge one.

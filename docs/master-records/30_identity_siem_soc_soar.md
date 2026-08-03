# Identity — SIEM / SOC / SOAR

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).

| Field | Value |
|---|---|
| Domain | Identity |
| Connector package | — |
| Plan phase | Excl. |
| Sourcing | Exclude |
| **Overall status** | 🚫 **Excluded (by plan)** — no connector; optional audit feed-out only |

## Plan says
- **HOW**: **EXCLUDED** — optional Control Tower audit feed-out to client SIEM; anything richer = separately scoped A2A.
- **Direction**: Feed-out.

## What's built (code audit)
- No SIEM/SOC/SOAR connector. Audit/telemetry exists in `libs/cf-telemetry` and control-plane audit logs, but there is no productised SIEM feed-out connector.

## Upgrade path (if ever in scope)
1. Add an **audit feed-out** exporter (Control Tower → client SIEM) — a one-way sink, not a connector.
2. Anything richer (bi-directional SOAR) must be **separately scoped as A2A** (see `36_ecosystem_client_owned_agents.md`).

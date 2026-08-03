# Ecosystem — Client-owned agents (A2A gateway)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).

| Field | Value |
|---|---|
| Domain | Ecosystem |
| Implementation | A2A gateway |
| Plan phase | W2+ |
| Sourcing | Build |
| **Overall status** | ⚪ **Docs-only / Not implemented** — no A2A gateway code exists |

## Plan says
- **HOW**: **A2A gateway** — agent-card registry, per-agent Keycloak client, capability grants via OpenFGA tuples, untrusted-by-default.
- **Auth**: A2A tokens.
- **Direction**: Call.

## What's built (code audit)
- **Nothing runnable** — no A2A gateway in `services/` or `libs/`. Only planning/requirements docs (`../connectors-requirement/connector_build_requirements.md` §13.1, `../planning/connector_integration_plan.md`).
- Building blocks that would be reused exist: Keycloak clients (`libs/cf-auth`), an authz lib (`libs/cf-authz`).

## Upgrade path (to build)
1. Design the **agent-card registry** + per-agent Keycloak client provisioning.
2. Model capability grants as **OpenFGA tuples** via `libs/cf-authz`; untrusted-by-default posture.
3. Gate inbound agent calls through the policy plane; mint/verify **A2A tokens**.
4. Collect A2A capability declarations from automation owners (per §W2).

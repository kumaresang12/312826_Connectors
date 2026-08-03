# Identity — IAM provisioning

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).

| Field | Value |
|---|---|
| Domain | Identity |
| Connector package | — |
| Plan phase | Excl. |
| Sourcing | Exclude |
| **Overall status** | 🚫 **Excluded (by plan)** — provisioning is guardrail-blocked |

## Plan says
- **HOW**: **EXCLUDED** — load-time guardrail; open decision on SD password split tracked.
- **Direction**: —

## What's built (code audit)
- No IAM provisioning connector. `entra-id` is **read-only** by design (see `26_identity_idp_sso_entra.md`); write/provisioning is intentionally absent and should be blocked at load time.

## Upgrade path (if ever in scope)
1. Keep provisioning **guardrail-blocked** unless explicitly re-scoped.
2. Resolve the open **SD password-split** decision before any directory-write capability is considered.

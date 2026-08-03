# Endpoint — Software distribution / imaging

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/software-dist/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Endpoint |
| Connector package | `software-dist` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build |
| **Overall status** | 🟠 **Scaffold** — R + deploy Action; staged-rollout OPA + license check not enforced; imaging excluded per plan |

## Plan says
- **HOW**: **P1** deploy API; staged-rollout OPA (pilot→broad), license entitlement check pre-deploy; imaging excluded initially.
- **Auth**: Service account (Vault).
- **Direction**: **Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_packages` | BATCH | R |
| `get_package` | REQUEST_RESPONSE | R |
| `list_deployments` | BATCH | R |
| `deploy_package` | REQUEST_RESPONSE | Action (staged; no uninstall/retire/wipe) |

- **Auth implemented**: API key/token via configurable header (`api_key`, Vault KV) — SCCM/Intune Win32/Tanium/BigFix-style. ✅
- **Ingestion**: none. **Tests**: 1 file (~25 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| Action | ✓ | ✅ `deploy_package` |
| R (context) | — | ✅ packages/deployments |

## Gaps / deviations
1. **No staged-rollout OPA** (pilot→broad) enforcement — the guardrail is only "no uninstall/retire".
2. **No license entitlement check** pre-deploy.
3. No approval gating / `classification`.

## Upgrade path (to production)
1. Enforce **staged rollout** via OPA (pilot ring → broad) and a pre-deploy **license entitlement** check.
2. Gate `deploy_package` via approvals; set `classification`.
3. Confirm product + service account (per §W2).

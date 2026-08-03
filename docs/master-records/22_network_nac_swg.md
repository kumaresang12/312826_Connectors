# Network — NAC / SWG

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/nac-swg/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Network |
| Connector package | `nac-swg` **v0.1.0** |
| Plan phase | W3 |
| Sourcing | Build (**confirm vendor**) |
| **Overall status** | 🟢 **Built (reference)** — read-only as the plan intends; matches scope exactly |

## Plan says
- **HOW**: **P1** read-only API tools.
- **Auth**: API SA scoped read (Vault).
- **Direction**: **R**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_policies` | BATCH | R |
| `list_endpoints` | BATCH | R |
| `get_endpoint` | REQUEST_RESPONSE | R |

- **Auth implemented**: API key via configurable header (Vault KV). ✅ (ISE/ClearPass/Zscaler-style generic REST.)
- **Ingestion**: none. README explicitly states **no enforce/quarantine/mutate**. **Tests**: 1 file (~21 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ (read-only, matches plan) |

## Gaps / deviations
- None functionally — this is the one row where built scope == plan scope. Only vendor confirmation + hardening remain.

## Upgrade path (to production)
1. Confirm NAC/SWG vendor; pin read scopes.
2. Live integration tests; keep read-only (no enforce lane per plan).

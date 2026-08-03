# Database — Backup tooling

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/backup/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Database |
| Connector package | `backup` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build |
| **Overall status** | 🟢 **Built (reference)** — status reads + sandbox restore-test Action; live restore correctly excluded; allowlist not enforced in code |

## Plan says
- **HOW**: **P1** status reads; restore-test to sandbox targets only (allowlist); live restore excluded.
- **Auth**: Backup SA (Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_backup_jobs` | BATCH | R |
| `get_backup_job` | REQUEST_RESPONSE | R |
| `list_restore_points` | BATCH | R |
| `trigger_restore_test` | REQUEST_RESPONSE | Action (sandbox restore-verification; **not** production restore) |

- **Auth implemented**: API key via configurable header (Vault KV). ✅ (Veeam/Commvault/Rubrik-style generic REST.)
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ `trigger_restore_test` (sandbox only) |

## Gaps / deviations
1. **Sandbox-target allowlist** is conceptual — the connector labels the action sandbox-only but doesn't enforce a target allowlist in code.
2. No `classification`/approvals on restore-test.

## Upgrade path (to production)
1. Enforce a **sandbox-target allowlist** (reject non-sandbox targets); keep live restore excluded.
2. Gate restore-test via approvals; set `classification`.
3. Confirm backup product + SA + sandbox targets (per §W2).

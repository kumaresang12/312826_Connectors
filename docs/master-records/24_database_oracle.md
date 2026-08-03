# Database — Oracle

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/oracle/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Database |
| Connector package | `oracle` **v0.1.0** |
| Plan phase | W2–W3 |
| Sourcing | Build (+ Fivetran) |
| **Overall status** | 🟡 **Partial** — read-only verify built with static Vault creds; same dynamic-creds/JIT/ops gaps as MSSQL |

## Plan says
- **HOW**: Same pattern as MSSQL (Vault dynamic Oracle users).
- **Auth**: Vault dynamic; JIT.
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `query` | BATCH (read-only SELECT/WITH guard) | R |
| `list_tables` | BATCH (from `all_tables`) | R |

- **Auth implemented**: Oracle schema login (`username` + **static Vault `password`**). Injectable `SqlBackend` + `oracledb` fallback. ✅ read; ❌ dynamic/JIT.
- **Ingestion**: none. **Tests**: 1 file (~23 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R (verify) | ✓ | ✅ |
| Action (ops) | ✓ | ❌ |
| Dynamic creds / JIT | ✓ | ❌ |

## Gaps / deviations
- Identical to MSSQL: static Vault KV password instead of Vault **dynamic** Oracle users; no ops/Action lane.

## Upgrade path (to production)
1. Enable Vault **database engine** for Oracle dynamic users; switch secret to `vault_dynamic`.
2. Add JIT ops lane (W3) with approvals + `classification`.
3. Read-replication via Fivetran (buy); DBA provisioning (per §W2).

# Database — MS SQL

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `connectors/mssql/src/…/connector.py`; CDC reference: `connectors/postgres-cdc`.

| Field | Value |
|---|---|
| Domain | Database |
| Connector package | `mssql` **v0.1.0** |
| Plan phase | W2 verify → W3 ops |
| Sourcing | Build (+ Fivetran for read lane) |
| **Overall status** | 🟡 **Partial** — read-only verify lane built with static Vault creds; Vault **dynamic** creds + JIT + ops lane not wired |

## Plan says
- **HOW**: **P1** + Vault **database engine**: ephemeral SQL logins (TTL ≤15m), JIT for ops; allowlisted diagnostic queries only; replication (buy) separate.
- **Auth**: Vault dynamic creds; JIT.
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `query` | BATCH (read-only SELECT/WITH, `ensure_read_only()` guard) | R |
| `list_tables` | BATCH | R |

- **Auth implemented**: SQL login (`username` + **static Vault `password`**), not Vault **dynamic** DB creds. Injectable `SqlBackend` + real `pyodbc` fallback. ✅ read; ❌ dynamic/JIT.
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R (verify) | ✓ | ✅ | read-only guarded query |
| Action (ops, W3) | ✓ | ❌ | no ops/DML lane |
| Dynamic creds / JIT | ✓ | ❌ | static Vault KV password today |

## Gaps / deviations
1. **Static creds, not dynamic** — plan mandates Vault **database engine** ephemeral logins (TTL ≤15m) + JIT. The broker supports `vault_dynamic` (`libs/cf-auth`) but the worker resolver uses static KV; the DB engine isn't bootstrapped locally.
2. **No ops/Action lane** (W3) — only read-only diagnostics.

## Upgrade path (to production)
1. Enable the **Vault database engine**; switch `mssql` secret to `auth_profile="vault_dynamic"` and wire `BrokerBackedSecretResolver` in the worker (see `27_identity_vault_kms.md`).
2. Add **JIT** ops lane (W3) with approvals + `classification`; keep query allowlist.
3. Separate read-replication lane via **Fivetran** (buy).
4. DBA provisioning of service logins into the Vault DB engine (per §W2).

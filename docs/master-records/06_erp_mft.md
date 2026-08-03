# ERP — MFT (Managed File Transfer)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/mft/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | ERP (also Knowledge "file shares") |
| Connector package | `mft` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Build |
| **Overall status** | 🟢 **Built (reference)** — SFTP R + Action lanes complete; inline DLP scan not wired into this connector |

## Plan says
- **HOW**: **P5** SFTP with vaulted keys; inline PII/DLP scan; retransfer/move actions human-gated.
- **Auth**: SFTP key-pair (Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_files` | BATCH (PAGINATION, capped) | R |
| `stat_file` | REQUEST_RESPONSE | R |
| `put_file` | REQUEST_RESPONSE | Action (upload) |
| `move_file` | REQUEST_RESPONSE | Action (rename/move) |

- **Auth implemented**: `auth_method=password` (Vault `password`) **or** `auth_method=key` (Vault `private_key` PEM). ✅ Matches "vaulted keys". Injectable `SFTPTransport` (paramiko default).
- **Ingestion**: none. **Tests**: 1 file (~34 tests, largest connector).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ `put_file`, `move_file` |

## Gaps / deviations
1. **No inline DLP/PII scan** inside the connector — plan wants scan on transfer. DLP exists as a platform service (`services/dlp`) but is not invoked from `mft`.
2. **Actions not human-gated** in-connector; no `classification` set.

## Upgrade path (to production)
1. Wire `put_file`/`move_file` through `services/approvals` (human-gate) and set `classification`.
2. Invoke DLP scan (`/v1/dlp/scan`) on file contents before/after transfer.
3. Add in-network worker deployment mode for shares behind the client boundary.
4. SFTP key-pair provisioning + PII-scan policy sign-off (per §W1 prereqs).

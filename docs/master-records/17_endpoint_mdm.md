# Endpoint — MDM (mobile device management)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/mdm/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Endpoint |
| Connector package | `mdm` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Broker/Build (**confirm vendor**) |
| **Overall status** | 🟠 **Scaffold** — vendor-agnostic OAuth2 REST, R + bounded command Action; per-OS matrix + vendor confirmation pending |

## Plan says
- **HOW**: **P1** MDM API adapter after vendor confirmation; per-OS behavior matrix in evals; in-region tenant.
- **Auth**: MDM OAuth (Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_devices` | BATCH (offset) | R |
| `get_device` | REQUEST_RESPONSE | R |
| `send_device_command` | REQUEST_RESPONSE | Action (LOCK/SYNC/RESTART…; **WIPE/RETIRE refused in `plan()`**) |

- **Auth implemented**: OAuth2 client-credentials (`client_secret` in Vault), configurable `base_url`/`token_url`/`devices_path`. ✅
- **Ingestion**: none. **Tests**: 1 file (~27 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ bounded command allowlist |

## Gaps / deviations
1. **Vendor not confirmed** — generic MDM REST shape; needs real product paths.
2. **No per-OS behavior matrix** in evals (plan requirement).
3. No `classification`/approval gating on commands.

## Upgrade path (to production)
1. Confirm MDM vendor (46k mobile fleet); pin paths/scopes; in-region tenant.
2. Build the **per-OS behavior matrix** into the eval harness.
3. Gate destructive-adjacent commands via approvals; set `classification`.

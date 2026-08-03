# Network — Network mgmt / controller

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/network-controller/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Network |
| Connector package | `network-controller` **v0.1.0** |
| Plan phase | W3 (last) |
| Sourcing | Build (**confirm vendor**) |
| **Overall status** | 🟠 **Scaffold** — R + bounded interface Action; no NETCONF/SSH-CA, no core-device exclusion enforcement |

## Plan says
- **HOW**: **P1** controller API + NETCONF/SSH via Vault SSH-CA short-lived certs; read tools first; access-port-only actions; core devices excluded; break-glass outside agent scope.
- **Auth**: Device SA / cert via Vault.
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_devices` | BATCH | R |
| `get_device` | REQUEST_RESPONSE | R |
| `list_interfaces` | BATCH | R |
| `set_interface_admin_state` | REQUEST_RESPONSE | Action (port up/down) |

- **Auth implemented**: API key via configurable header (Vault KV). ✅ for controller API; ❌ **no SSH-CA / NETCONF** path.
- **Ingestion**: none. **Tests**: 1 file (~25 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ `set_interface_admin_state` |

## Gaps / deviations
1. **No NETCONF/SSH via Vault SSH-CA** — only controller REST. SSH-CA engine isn't bootstrapped (see `27_identity_vault_kms.md`).
2. **No access-port-only / core-device-exclusion** enforcement in code.
3. Vendor not confirmed; no `classification`/approvals; no break-glass boundary.

## Upgrade path (to production)
1. Confirm controller vendor; pin paths/auth.
2. Add **NETCONF/SSH** with **Vault SSH-CA** short-lived certs (enable the SSH-CA engine).
3. Enforce **access-port-only** actions + **core-device exclusion** via OPA; gate via approvals; set `classification`.
4. Vault SSH-CA onboarding + break-glass runbook (per §W3).

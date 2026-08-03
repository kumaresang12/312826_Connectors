# Network — Firewalls

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/firewall/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Network |
| Connector package | `firewall` **v0.1.0** |
| Plan phase | W3 |
| Sourcing | Build |
| **Overall status** | 🟠 **Scaffold** — R + rule-status Action; no agent-managed-address-group scoping or diff-in-approval |

## Plan says
- **HOW**: **P1** firewall API; narrowly scoped actions (agent-managed address-group only), diff-in-approval; core excluded.
- **Auth**: Firewall API SA (Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_rules` | BATCH | R |
| `get_rule` | REQUEST_RESPONSE | R |
| `list_objects` | BATCH | R |
| `set_rule_status` | REQUEST_RESPONSE | Action (enable/disable one existing rule) |

- **Auth implemented**: API key via configurable header (Vault KV). ✅ (Panorama/FortiManager/FMC-style generic REST.)
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ `set_rule_status` |

## Gaps / deviations
1. **Action too broad vs plan** — plan scopes writes to an **agent-managed address-group only** with **diff-in-approval**; current `set_rule_status` toggles any existing rule with no diff/approval.
2. **No core-device exclusion** enforcement; no `classification`.

## Upgrade path (to production)
1. Restrict mutations to an **agent-managed address-group**; add **diff-in-approval** payloads via `services/approvals`.
2. Enforce core-device exclusion (OPA); set `classification`.
3. Confirm firewall vendor + API SA (per §W3).

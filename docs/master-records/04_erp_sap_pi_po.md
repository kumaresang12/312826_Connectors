# ERP — SAP PI / PO (Message Monitoring)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/sap-pi/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | ERP |
| Connector package | `sap-pi` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Reuse/Build |
| **Overall status** | 🟢 **Built (reference)** — R + reprocess Action built; the P2 poll→event lane is not wired |

## Plan says
- **HOW**: **P1** monitoring API reads + resend/resume actions; **P2** poll message status → `conn.sap_pipo.*.interface.error`.
- **Auth**: Interface/technical user (Vault).
- **Direction**: **R / Event**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_messages` | BATCH (time-window cursor) | R |
| `get_message` | REQUEST_RESPONSE | R |
| `reprocess_message` | REQUEST_RESPONSE | Action (resend/restart; cancel/delete/expire rejected in `plan`) |

- **Auth implemented**: HTTP Basic (`username` + Vault `password`). ✅
- **Ingestion**: none.
- **Tests**: 1 file (~26 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | message monitoring reads |
| Action | (implied by resend) | ✅ | guarded `reprocess_message` |
| Event (P2 poll→`interface.error`) | ✓ | ❌ | no scheduled poll emitting error events |

## Gaps / deviations
1. **No P2 event lane** — the plan's "poll message status → `conn.sap_pipo.*.interface.error`" is not implemented; only on-demand reads exist.
2. Plan lists Direction as **R/Event**; built is **R/Action** (reprocess). Event lane missing.

## Upgrade path (to production)
1. Add a scheduled poll (via `scheduler`) that runs `list_messages` filtered to error status and emits events onto `cf.events.{tenant}.sap-pi.*`.
2. Set `classification` on `reprocess_message` and gate via approvals.
3. Error-semantics workshop with the SAP integration team (per §W1 prereqs); live-PI/PO tests.

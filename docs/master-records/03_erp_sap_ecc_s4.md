# ERP — SAP ECC / S4

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/sap/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | ERP |
| Connector package | `sap` **v0.1.0** |
| Plan phase | W1 read → W2/W3 act |
| Sourcing | Reuse/Build |
| **Overall status** | 🟢 **Built (reference)** — R + W (create) implemented; no IDoc/RFC lane; SoD guardrails not enforced |

## Plan says
- **HOW**: **P1** OData v2/v4 (CSRF-handled) + RFC/BAPI via BTP for non-OData; **P5** IDoc files; **SoD tags** on every write/action tool.
- **Auth**: Comm/technical user; OAuth on BTP; Vault-held; SoD-checked.
- **Direction**: **R → Action** (W1 read, later act).

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `query_entities` | BATCH (PAGINATION) | R — OData entity-set read |
| `get_entity` | REQUEST_RESPONSE | R — single fetch |
| `create_entity` | REQUEST_RESPONSE | W — POST create (X-CSRF-Token handshake) |

- **Auth implemented**: HTTP Basic (`username` + Vault `password`), `sap_client` optional. Real OData v2/v4 pagination + CSRF handshake before write. ✅
- **Ingestion**: none (`ingestion=()`).
- **Tests**: 1 file (~29 tests), fake-HTTP.

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | OData read + pagination |
| W / Action | ✓ (W2/W3) | ✅ create only | no update/delete; no BAPI/RFC actions |
| IDoc files (P5) | ✓ | ❌ | not implemented |

## Gaps / deviations
1. **Auth**: plan wants **OAuth on BTP** for the technical user; implementation is **HTTP Basic**. Fine for classic Gateway, needs OAuth for BTP-fronted scenarios.
2. **No RFC/BAPI lane** (BTP) and **no IDoc P5** file lane.
3. **No SoD enforcement** — plan mandates SoD tags on every write; `create_entity` has no SoD/segregation gating and no `classification`.

## Upgrade path (to production)
1. Add OAuth client-credentials auth mode for BTP-fronted OData.
2. Add `update_entity` (MERGE/PATCH) and named BAPI/RFC action capabilities via BTP.
3. Attach **SoD tags + approval gating** to all write/action capabilities; set `Capability.classification`.
4. Add the **IDoc file** (P5) lane if in scope (reuse `mft` SFTP transport).
5. Live-Gateway integration tests; SoD ruleset sign-off (per §W2 prereqs).

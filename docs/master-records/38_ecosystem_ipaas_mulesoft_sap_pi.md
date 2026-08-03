# Ecosystem — iPaaS (MuleSoft / SAP PI)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/mulesoft/src/…/connector.py` (SAP PI covered by `04_erp_sap_pi_po.md`).

| Field | Value |
|---|---|
| Domain | Ecosystem |
| Connector package | `mulesoft` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Reuse/Broker |
| **Overall status** | 🟢 **Built (reference)** — R + flow-trigger Action over Anypoint; one-system-of-record matrix not enforced |

## Plan says
- **HOW**: Coexistence — consume existing iPaaS integrations as MCP (MuleSoft MCP Connector/Flex Gateway) via the registry; one-system-of-record-per-integration matrix; GxP/PRC off 3rd-party cloud.
- **Auth**: Via existing iPaaS auth.
- **Direction**: **R / W**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_applications` | BATCH | R |
| `list_apis` | BATCH | R |
| `get_application` | REQUEST_RESPONSE | R |
| `trigger_flow` | REQUEST_RESPONSE | Action (POST to a flow path) |

- **Auth implemented**: Anypoint connected-app OAuth2 client-credentials (`client_secret` Vault). ✅
- **Ingestion**: none. **Tests**: 1 file.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ apps/apis metadata |
| W (trigger) | ✓ | ✅ `trigger_flow` |

## Gaps / deviations
1. **Coexistence via registry** — plan prefers consuming iPaaS as MCP via the MCP-by-URL registry (see `37_ecosystem_3rd_party_agents_marketplace.md`); this connector is a direct Anypoint client instead.
2. **No one-system-of-record matrix** enforcement; no GxP/PRC guardrail on 3rd-party cloud; no `classification`.

## Upgrade path (to production)
1. Decide coexistence model: keep direct connector vs register MuleSoft MCP Connector/Flex Gateway via the registry.
2. Enforce the **one-system-of-record-per-integration** matrix; add GxP/PRC guardrails.
3. Gate `trigger_flow` via approvals; set `classification`.

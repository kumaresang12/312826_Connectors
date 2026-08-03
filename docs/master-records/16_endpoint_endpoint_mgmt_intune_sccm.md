# Endpoint — Endpoint mgmt (Intune / SCCM-class)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/intune/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Endpoint |
| Connector package | `intune` **v0.1.0** (Graph). SCCM AdminService: not built |
| Plan phase | W1–W2 |
| Sourcing | Broker/Build (**confirm vendor**) |
| **Overall status** | 🟢 **Built (reference)** — Intune/Graph R + sync Action; SCCM AdminService lane absent; ring/canary OPA not enforced |

## Plan says
- **HOW**: **P1** Graph (Intune) / AdminService (SCCM) → device/patch/compliance tools; ring/canary caps enforced by OPA on fleet actions.
- **Auth**: Entra app (OAuth/cert, Vault).
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_managed_devices` | BATCH (`@odata.nextLink`) | R |
| `list_compliance_policies` | BATCH | R |
| `get_managed_device` | REQUEST_RESPONSE | R |
| `sync_device` | REQUEST_RESPONSE | Action (check-in / policy sync; no wipe/retire) |

- **Auth implemented**: Entra OAuth2 client-credentials (`client_secret` in Vault); real Graph `deviceManagement` paths. ✅ (cert-based auth not yet).
- **Ingestion**: none. **Tests**: 1 file (~25 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | devices + compliance |
| Action | ✓ | ✅ `sync_device` (safe only) |
| SCCM AdminService | ✓ | ❌ | Intune/Graph only |

## Gaps / deviations
1. **SCCM AdminService** lane not built — only Intune/Graph.
2. **No ring/canary OPA** enforcement on fleet actions.
3. Cert-based Entra auth not implemented (secret only); no `classification`.

## Upgrade path (to production)
1. Confirm the client's endpoint-mgmt product(s); add an SCCM AdminService adapter if needed.
2. Enforce **ring/canary** staging + OPA policy on any fleet-affecting action; gate via approvals.
3. Add cert-based Entra app auth.
4. App registration + vendor confirmation (per §W2 prereqs).

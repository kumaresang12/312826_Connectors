# ERP — Job scheduler (Tidal-class)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/tidal-scheduler/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | ERP |
| Connector package | `tidal-scheduler` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Build (**confirm vendor**) |
| **Overall status** | 🟠 **Scaffold** — full R + rerun Action, vendor-agnostic REST shape; needs vendor confirmation + relay-agent path |

## Plan says
- **HOW**: **P1** scheduler API; if unreachable, in-network relay agent (outbound to NATS); dependency-graph in approval cards.
- **Auth**: API token / agent creds in Vault.
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_jobs` | BATCH (flexible envelope pagination) | R |
| `list_job_runs` | BATCH | R |
| `get_job` | REQUEST_RESPONSE | R |
| `rerun_job` | REQUEST_RESPONSE | Action (restart/rerun) |

- **Auth implemented**: HTTP Basic (`username` + Vault `password`); configurable `jobs_path` / `jobruns_path`. ✅
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ `rerun_job` |

## Gaps / deviations
1. **Vendor not confirmed** — the connector is a generic scheduler REST shape (Tidal/Redwood-style). Real endpoint paths + auth must be confirmed with the client.
2. **No relay-agent fallback** for unreachable in-network schedulers (plan's outbound-to-bus agent).
3. **No dependency-graph** surfaced into approval cards.

## Upgrade path (to production)
1. **Confirm the scheduler vendor** and pin real paths/auth (token vs basic).
2. Build the in-network **relay agent** (outbound-only) for isolated schedulers.
3. Enrich `rerun_job` approval payloads with the job dependency graph; gate via approvals; set `classification`.
4. Live integration tests against the confirmed product.

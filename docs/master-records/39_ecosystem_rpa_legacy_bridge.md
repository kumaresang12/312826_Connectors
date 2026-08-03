# Ecosystem — RPA (legacy bridge)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/rpa/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Ecosystem |
| Connector package | `rpa` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build (fallback only) |
| **Overall status** | 🟢 **Built (reference)** — R + start-job Action; per-bot onboarding/justification + human-gate not enforced in code |

## Plan says
- **HOW**: RPA orchestrator API; per-bot onboarding with "no API available" justification; human-gated; quarterly retirement review.
- **Auth**: Bot SA (Vault).
- **Direction**: **Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_processes` | BATCH | R |
| `list_jobs` | BATCH | R |
| `start_job` | REQUEST_RESPONSE | Action (dispatch a bot run) |

- **Auth implemented**: OAuth2 client-credentials (`client_secret` Vault); configurable `processes_path`/`jobs_path`. README frames it as a **legacy fallback**. ✅
- **Ingestion**: none. **Tests**: 1 file.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| Action | ✓ | ✅ `start_job` |
| R (context) | — | ✅ processes/jobs |

## Gaps / deviations
1. **No per-bot onboarding / "no API available" justification** workflow; no **human-gate** on `start_job`; no `classification`.
2. **No quarterly retirement review** tracking.

## Upgrade path (to production)
1. Add per-bot onboarding with a mandatory "no API available" justification record.
2. Human-gate `start_job` via approvals; set `classification`.
3. Track a quarterly retirement review; bot SA into Vault + bot inventory (per §W2).

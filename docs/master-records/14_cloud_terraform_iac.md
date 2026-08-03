# Cloud — Terraform / IaC

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/terraform/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Cloud |
| Connector package | `terraform` **v0.1.0** |
| Plan phase | W3 |
| Sourcing | Build |
| **Overall status** | 🟢 **Built (reference)** — pipeline-trigger pattern implemented (plan/apply); destroy guarded; plan-hash pinning not enforced |

## Plan says
- **HOW**: **P4** pipeline-trigger — agents call plan/apply of the CI pipeline (plan-hash pinned), never raw CLI; state stays in client account.
- **Auth**: Pipeline role (Vault/STS).
- **Direction**: **Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_workspaces` | BATCH | R |
| `list_runs` | BATCH | R |
| `get_run` | REQUEST_RESPONSE | R |
| `create_run` | REQUEST_RESPONSE | Action (plan / plan+apply; **destroy rejected in `plan()`**) |

- **Auth implemented**: API token via configurable header (`api_key`, Vault KV) — TFC/Spacelift/Env0/Scalr-style. Vendor-agnostic. ✅ for token; ❌ no STS pipeline-role.
- **Ingestion**: none. **Tests**: 1 file (~25 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| Action | ✓ | ✅ `create_run` (destroy guarded) |
| R (context) | — | ✅ workspaces/runs reads |

## Gaps / deviations
1. **No plan-hash pinning** — plan requires apply to be pinned to a reviewed plan hash; current `create_run` does not enforce it.
2. **Auth is API token**, not the plan's **pipeline role (Vault/STS)**.
3. No approval gating / `classification` on `create_run`.

## Upgrade path (to production)
1. Enforce **plan-hash pinning**: `create_run(apply)` must reference a prior plan's hash; reject unpinned applies.
2. Gate applies via approvals (human), set `classification`.
3. Add pipeline-role/STS auth mode where the backend supports it; keep state in client account.
4. Terraform pipeline role + state-backend wiring (per §W3 prereqs).

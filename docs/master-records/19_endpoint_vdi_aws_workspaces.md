# Endpoint — VDI (AWS WorkSpaces)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/aws-workspaces/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Endpoint |
| Connector package | `aws-workspaces` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Reuse/Build |
| **Overall status** | 🟢 **Built (reference)** — R + safe power Actions; rebuild/terminate deliberately excluded |

## Plan says
- **HOW**: **P4** WorkSpaces toolset on the `aws` connector; session-safety check before reboot/rebuild.
- **Auth**: AWS IAM role.
- **Direction**: **R / Action**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_workspaces` | BATCH | R |
| `get_workspace` | REQUEST_RESPONSE | R |
| `reboot_workspace` | REQUEST_RESPONSE | Action |
| `start_workspace` | REQUEST_RESPONSE | Action |
| `stop_workspace` | REQUEST_RESPONSE | Action |

- **Auth implemented**: IAM base creds in Vault + optional `sts:AssumeRole`; `directory_id` scoping. Real boto3 + fake. ✅
- **Note**: shipped as its own `aws-workspaces` package (plan implies it rides the `aws` connector — minor packaging difference).
- **Ingestion**: none. **Tests**: 1 file (~27 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| Action | ✓ | ✅ power ops only (reboot/start/stop) |

## Gaps / deviations
1. **No session-safety check** before reboot (plan requires it before reboot/rebuild).
2. **Rebuild/terminate** intentionally excluded (guardrail) — matches conservative intent; note if rebuild is later needed.
3. No `classification`/approval gating.

## Upgrade path (to production)
1. Add a **session-safety** precondition (active-session check) before `reboot_workspace`.
2. Prefer IRSA base auth; gate power ops via approvals; set `classification`.

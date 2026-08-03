# Cloud — Cost / billing (Cost Explorer / CUR)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/aws-cost/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Cloud |
| Connector package | `aws-cost` **v0.1.0** |
| Plan phase | W2–W3 |
| Sourcing | Vendor-official + buy |
| **Overall status** | 🟢 **Built (reference)** — read-only Cost Explorer complete; CUR→lakehouse (buy) out of scope |

## Plan says
- **HOW**: **P4** read-only role for Cost Explorer tools; **P6-buy** CUR → lakehouse via Fivetran.
- **Auth**: Read-only IAM role.
- **Direction**: **R**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `get_cost_and_usage` | BATCH | R |
| `get_cost_forecast` | REQUEST_RESPONSE | R |

- **Auth implemented**: IAM base creds in Vault + optional `sts:AssumeRole` (read-only CE role). `granularity` config. Real boto3 backend + fake. ✅
- **Ingestion**: none — explicitly "read-only, no action lane". **Tests**: 1 file (~25 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| R | ✓ | ✅ |
| CUR→lakehouse (buy) | ✓ | ❌ (Fivetran, external) |

## Gaps / deviations
1. Same IRSA-vs-static-base-key note as `aws-compute` (STS assume works, but base cred is a Vault key).
2. CUR bulk replication is a **buy** decision (Fivetran) — not this connector.

## Upgrade path (to production)
1. Prefer IRSA/read-only role as base auth.
2. Close the **Fivetran** buy decision for the CUR→lakehouse analytics lane (deployment model + MAR pricing, per §W2).
3. Live-account read tests.

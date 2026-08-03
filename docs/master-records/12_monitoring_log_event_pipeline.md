# Monitoring — Log / event pipeline

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/log-pipeline/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Monitoring |
| Connector package | `log-pipeline` **v0.1.0** |
| Plan phase | W2 |
| Sourcing | Build + buy |
| **Overall status** | 🟡 **Partial** — read/search built; the P3 continuous stream (Kafka consumer → signals/lakehouse) is not built |

## Plan says
- **HOW**: **P3** Kafka consumer group → filter/aggregate → bus signals; bulk landing to lakehouse (Fivetran, buy).
- **Auth**: Stream creds (Vault); consumer group.
- **Direction**: **Stream-in**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `search_logs` | BATCH (time-windowed, cursor) | R |
| `list_sources` | BATCH | R |

- **Auth implemented**: API key/token via configurable header (Vault KV). ✅ for poll-read.
- **Ingestion**: none. **Tests**: 1 file (~20 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| Stream-in (P3) | ✓ | ❌ | connector is **poll/search**, not a continuous consumer |
| Lakehouse landing (buy) | ✓ | ❌ | Fivetran, external |

## Gaps / deviations
1. **No STREAM mode** — despite the name, this is a poll-based read surface; the plan's continuous Kafka consumer → filtered signals is absent.
2. Lakehouse bulk landing is a **buy** (Fivetran).

## Upgrade path (to production)
1. Add a **streaming consumer** lane (Kafka consumer group) that filters/aggregates into `cf.events.*` signals — likely a service, not a request/response connector capability.
2. Close the Fivetran buy for bulk lakehouse landing.
3. Stream credentials + consumer group provisioning (per §W2).

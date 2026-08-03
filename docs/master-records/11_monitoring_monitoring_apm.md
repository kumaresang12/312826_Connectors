# Monitoring — Monitoring & APM

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/monitoring-apm/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | Monitoring |
| Connector package | `monitoring-apm` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Broker/Build (**confirm vendor**) |
| **Overall status** | 🟡 **Partial** — R + acknowledge Action built; P2 alert-webhook→event lane and noise controls not built |

## Plan says
- **HOW**: **P1** read tools per vendor adapter; **P2** alert webhooks (HMAC) → `conn.monitoring.*.alert.fired` → triage; noise controls (dedup/severity floor/flap suppression).
- **Auth**: Read API key (Vault).
- **Direction**: **R / Event**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_alerts` | BATCH | R |
| `list_monitors` | BATCH | R |
| `query_metrics` | REQUEST_RESPONSE | R |
| `acknowledge_alert` | REQUEST_RESPONSE | Action |

- **Auth implemented**: API key via configurable header + optional second **app key** (Datadog-style dual key), both Vault-held. ✅ Vendor-agnostic.
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | alerts/monitors/metrics |
| Action | (ack) | ✅ | `acknowledge_alert` |
| Event (P2 alert webhook) | ✓ | ❌ | no HMAC alert intake / noise controls |

## Gaps / deviations
1. **No P2 alert-webhook lane** — plan wants `alert.fired` events with **dedup / severity floor / flap suppression**; none implemented.
2. **Vendor not confirmed** — generic adapter; check for a vendor MCP on AWS Marketplace (register-by-URL candidate).
3. No `classification` on `acknowledge_alert`.

## Upgrade path (to production)
1. Add alert intake via `southbound-events` (client AWS ingress) → `cf.events.{tenant}.monitoring.alert.fired`, with **noise controls**.
2. Confirm APM vendor(s); consider register-by-URL vendor MCP.
3. Wire alert → triage workflow; set `classification` on ack.

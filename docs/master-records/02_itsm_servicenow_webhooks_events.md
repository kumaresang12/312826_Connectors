# ITSM — ServiceNow webhooks / events

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `connectors/servicenow/…/connector.py` (`ingest_events`), `services/southbound-events`, `services/northbound-events`.

| Field | Value |
|---|---|
| Domain | ITSM |
| Connector package | `servicenow` (`ingest_events`) + event-plane services |
| Plan phase | W1 |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — inbound normalization + event plane built; intake is queue-drain (by design), not a platform HMAC receiver |

## Plan says
- **HOW**: **P2** — Business Rule → outbound REST → **our HMAC receiver** → `conn.servicenow.*` → Temporal triage trigger; EventBridge in-region; MID server if on-prem.
- **Auth**: same OAuth app + webhook secret.
- **Direction**: **Event-in**.

## What's built (code audit)
- **Connector lane**: `ingest_events` (WEBHOOK mode, `classification=EVENT`) normalizes `incident` changes and `em_alert` Event-Management alerts into one event shape (`event_kind`, `event_id`, `occurred_at`, `severity`, `raw`). Unlisted source tables are dropped, not trusted. Needs **no outbound credentials** (execute short-circuits before auth).
- **Intake path** (`services/southbound-events`): **no platform HMAC inbound receiver** — deliberately. Vendor → **client's AWS** (API Gateway → EventBridge → SQS) → platform drains the queue via IAM role. Dedup seen-store + `EventEnvelope` construction + publish onward.
- **Republish** (`services/northbound-events`): emits `cf.events.{tenant}.{connector}`; results bridge maps `cf.results.*`/`cf.dlq.*` → `cf.events.*`.

## Direction coverage (plan vs built)
| Lane | Plan | Built |
|---|---|---|
| **Event-in** | ✓ | ✅ (via queue-drain intake, not HMAC receiver) |

## Gaps / deviations
1. **Intake mechanism differs from the plan**: plan describes a platform-side **HMAC receiver**; implementation intentionally keeps ingress in the **client AWS account** (API GW → EventBridge → SQS) and drains it. This is an architecture decision, not a bug — see `services/southbound-events/README.md`.
2. **Bus is Kafka `cf.events.*`**, not NATS `conn.servicenow.*` as the plan's wording implies.
3. No Temporal triage workflow wired specifically for ServiceNow events yet (generic run/results plumbing only).

## Upgrade path (to production)
1. Confirm the client ingress topology (API GW/EventBridge/SQS vs MID server for on-prem) and provision the IAM drain role.
2. Author the ServiceNow **Business Rules** that emit incident/alert changes.
3. Add a triage workflow that consumes `cf.events.{tenant}.servicenow.*` and fans into approvals/actions.
4. If a direct HMAC receiver is required for a client, add it as an alternate intake in `southbound-events` (the envelope/dedup layer is reusable).

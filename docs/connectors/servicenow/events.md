# ServiceNow inbound events (`ingest_events`)

This is the one lane the platform does **not** initiate against ServiceNow. The
instance pushes incident changes and Event Management alerts *in*; the connector
normalises them into a common event shape. It is the reference for landscape row
**L2**.

Capability: `ingest_events` — mode `WEBHOOK`, classification `EVENT`. Because it
is inbound, it is **not** an MCP tool and needs **no outbound credentials**
(`execute` skips the token exchange for it).

Design doc: [`docs/connectors/servicenow-event-intake-design.md`](../servicenow-event-intake-design.md)
· Service: [`services/southbound-events/README.md`](../../../services/southbound-events/README.md).

## Full path — instance push into the platform

```
ServiceNow instance
  │  Business Rule (incident) / Event Management (em_alert)
  │  POST (OAuth2 bearer)
  ▼
CLIENT AWS ACCOUNT (in-region)
  API Gateway ──▶ EventBridge bus ──▶ SQS queue ──▶ DLQ (redrive)
  ▼
southbound-events         ── assumes an IAM role in the client account, drains the queue
  │                          dedup key {tenant}:{table}:{sys_id}:{sys_updated_on}
  │                          builds an EventEnvelope (attributed to the queue's connection)
  ▼
northbound-events         ── publishes to  cf.events.{tenant}.servicenow
  ▼
  ├── tenant's own Kafka consumer
  └── northbound-webhooks ──▶ subscriber URL / ingestion-webhook-sink
```

> The connector's `ingest_events` capability can also *normalise* payloads when
> the runtime invokes it with `input["events"]` (`ServiceNowConnector.execute`,
> connector.py:562) — folding incident/alert differences into one shape. The
> queue-drain path above is how those payloads reach the platform.

## There is no public receiver

The landscape rules out "expose an HTTPS endpoint and have ServiceNow POST to
it". Row L2 requires events to travel via **the client's** AWS, in-region. So the
inbound edge lives in the client's account and the platform only drains the
resulting queue:

```
ServiceNow instance
   │  POST (OAuth2 bearer)
   ▼
CLIENT AWS ACCOUNT (in-region)
   API Gateway ──► EventBridge bus ──► SQS queue ──► DLQ (redrive)
   ▼
PLATFORM
   southbound-events ──► dedup ──► EventEnvelope ──► northbound-events
                                                         │
                                   cf.events.{tenant}.servicenow
                                        ┌────────────────┴───────────────┐
                                        ▼                                ▼
                              tenant Kafka consumer          northbound-webhooks / memory sink
```

Two consequences:
- **Event data never leaves the client's region** before it is on their own bus
  — residency is a property of the topology, not a promise.
- **The platform holds no ServiceNow credential for this lane.** ServiceNow
  authenticates to the client's gateway; the platform assumes an IAM role in the
  client's account to read the queue.

## What the connector does with an event

The runtime hands received payloads to `plan` as `input["events"]` (a batch) or
`input["body"]` (a single delivery). `_plan_ingest_events`:

- Keeps only events whose source table is in the connection's `event_tables`
  (default `incident`, `em_alert`); others are **dropped, not failed**, so one
  misconfigured Business Rule can't poison a batch. The drop count rides in
  `hints`.
- Builds a stable `plan_id` from a digest of the kept events' ids.

`execute` then normalises each event (`_normalise_event`) into:

| Field | Source |
|---|---|
| `event_kind` | `incident` or `alert` (mapped from the source table) |
| `event_id` | `"{table}:{sys_id}:{sys_updated_on}"` — stable per record *version* |
| `table`, `sys_id`, `operation`, `state`, `number` | from the raw payload |
| `occurred_at` | `sys_updated_on` converted to ISO-8601 (UTC) |
| `severity` | `severity` (alerts) or `priority` (incidents) folded into one field |
| `short_description` | `short_description` or `description` |
| `raw` | the full original payload |

The `event_id` design matters: `sys_id` alone would collapse every update of an
incident into the first; a per-delivery id would never dedup a re-fired Business
Rule. Pairing the record with its update stamp is stable under retry and distinct
under genuine change.

## Delivery semantics (`southbound-events`)

At-least-once with dedup, ordered **deliver → remember → ack**. Dedup key:
`{tenant}:{table}:{sys_id}:{sys_updated_on}`. A failed message is left unacked and
the batch continues; after the queue's redrive policy gives up it lands in the
DLQ, and `POST /v1/inbound/replay` pushes it back through the identical path.

Attribution comes from the **queue** the process was pointed at, never from the
payload (an inbound event carries no trustworthy tenant marker). One queue per
connection ⇒ one `southbound-events` process per connection.

### Configuration (`CF_SOUTHBOUND_` prefix)

| Variable | Default | Notes |
|---|---|---|
| `CF_SOUTHBOUND_TENANT` | — | Tenant the queue belongs to. |
| `CF_SOUTHBOUND_CONNECTION_ID` | — | Connection events are attributed to. |
| `CF_SOUTHBOUND_QUEUE_URL` | unset | Unset ⇒ in-memory source (dev only). |
| `CF_SOUTHBOUND_AWS_REGION` | `eu-west-2` | Must match the client's region. |
| `CF_SOUTHBOUND_ROLE_ARN` | unset | Role assumed in the client's account. |
| `CF_SOUTHBOUND_DATABASE_URL` | unset | Unset ⇒ dedup does not survive restart. |
| `CF_SOUTHBOUND_PUBLISH_BASE_URL` | unset | northbound-events base URL. |
| `CF_SOUTHBOUND_SEEN_RETENTION_DAYS` | `14` | Must exceed the longest plausible replay. |

## Running locally

There is no SQS locally, so `CF_SOUTHBOUND_QUEUE_URL` is left unset and an
in-memory source is wired. Drive the lane through `replay` (same dedup + publish
path a queued event takes). The service comes up on port **8093**:

```bash
docker compose -f deploy/local/docker-compose.yaml up -d southbound-events

curl -X POST localhost:8093/v1/inbound/replay \
  -H 'content-type: application/json' \
  -d '{"event":{"detail":{"table":"incident","sys_id":"abc123",
       "sys_updated_on":"2026-07-26 09:15:00"}}}'
```

Replaying the same event twice returns `duplicates: 1` (and still does after a
restart when a Postgres seen-store is configured).

HTTP surface (to operate the consumer):
- `GET /v1/inbound/health` — which source + seen-store are wired.
- `POST /v1/inbound/drain` — run one drain, return the tally.
- `POST /v1/inbound/replay` — inject one event, bypassing the queue.

## Where the events go next

Once on `cf.events.{tenant}.servicenow`, an inbound event is just another tenant
event: a tenant's own Kafka consumer can read it, and a webhook subscription can
deliver it out (including into Enterprise Memory via the sink — though note the
memory sink only ingests capabilities that declare an ingestion corpus, which for
ServiceNow is `sync_kb`, not `ingest_events`). See [webhook.md](./webhook.md).

# southbound-events

Inbound vendor event intake. The counterpart to `northbound-events`: that
plane pushes run results *out* to tenants, this one takes events the
vendor pushed *in* and lands them on the same tenant-facing bus.

Built for landscape row L2 (ServiceNow webhooks / event stream), which
scopes intake to **incidents and Event Management alerts**. See
[`docs/connectors/servicenow-event-intake-design.md`](../../docs/connectors/servicenow-event-intake-design.md)
for the full design and the client-side AWS artifacts.

## There is no public receiver here

The obvious design — expose an HTTPS endpoint, have ServiceNow POST to
it, verify an HMAC — is the one the landscape rules out. Row L2 requires
events to travel via *the client's* AWS EventBridge, in-region. So the
inbound edge lives in the client's account and this service only drains
the resulting queue:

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
                                    cf.events.{tenant}.{connector}
                                                          │
                                    ┌─────────────────────┴──────────┐
                                    ▼                                ▼
                          tenant Kafka consumer        northbound-webhooks
                                                        (HMAC-signed POST)
```

Publishing to northbound-events is not the end of the line, but it is
the end of *this* service's responsibility. Where the envelope goes next
depends on how that plane is configured: with
`CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS` set it lands on a durable tenant
topic that both a tenant's own consumer and the webhook plane read;
without it, northbound-events falls back to an in-process bus and the
envelope goes nowhere. Check `GET /v1/events/health` — it names the bus
in use.

Two consequences worth stating plainly:

- **Event data never leaves the client's region** before it is on their
  own bus. Residency is a property of the topology, not of a policy we
  promise to enforce.
- **The platform holds no vendor credential for this lane.** ServiceNow
  authenticates to the client's gateway; the platform assumes an IAM role
  in the client's account to read the queue. Nothing to rotate, and the
  client can revoke access without involving us.

## Delivery semantics

At-least-once with dedup, on purpose. The three side effects per message
are ordered **deliver → remember → ack**:

| Failure point | Result | Recoverable? |
|---|---|---|
| Before delivery | Queue redelivers | Yes |
| After delivery, before ack | Duplicate, absorbed by the seen-store | Yes |
| If we remembered or acked first | Silent loss | **No** |

The dedup key is `{tenant}:{table}:{sys_id}:{sys_updated_on}` — the
record paired with its update stamp. `sys_id` alone would collapse every
later update of an incident into the first; a per-delivery id would never
collide, which is exactly what a re-fired Business Rule produces.

A failed message is left unacked and the batch continues, so one bad
event cannot block the ones behind it. After the queue's redrive policy
gives up it lands in the DLQ, and `POST /v1/inbound/replay` pushes it
back through the identical path by hand.

## Configuration

All settings are env-driven with the `CF_SOUTHBOUND_` prefix.

| Variable | Default | Notes |
|---|---|---|
| `CF_SOUTHBOUND_TENANT` | — | Tenant the queue belongs to |
| `CF_SOUTHBOUND_CONNECTION_ID` | — | Connection the events are attributed to |
| `CF_SOUTHBOUND_QUEUE_URL` | unset | Unset ⇒ in-memory source (dev only) |
| `CF_SOUTHBOUND_AWS_REGION` | `eu-west-2` | Must match the client's region |
| `CF_SOUTHBOUND_ROLE_ARN` | unset | Role assumed in the client's account |
| `CF_SOUTHBOUND_DATABASE_URL` | unset | Unset ⇒ dedup does not survive restart |
| `CF_SOUTHBOUND_PUBLISH_BASE_URL` | unset | northbound-events base URL |
| `CF_SOUTHBOUND_SEEN_RETENTION_DAYS` | `14` | Must exceed the longest plausible replay |

Attribution comes from the queue the process was pointed at, never from
the payload: an inbound event carries no tenant marker we can trust.

One queue per connection, therefore one process per connection.

## Running

```bash
python -m southbound_events            # serve + drain
python -m southbound_events --check    # build the app and exit
```

In the local stack the service comes up on port **8093** with a
Postgres-backed seen-store, publishing to `northbound-events`:

```bash
docker compose -f deploy/local/docker-compose.yaml up -d southbound-events
```

There is no SQS locally, so `CF_SOUTHBOUND_QUEUE_URL` is deliberately left
unset and the process wires an in-memory source. Drive the lane through
`replay`, which takes the identical dedup and publish path a queued event
would:

```bash
curl -X POST localhost:8093/v1/inbound/replay \
  -H 'content-type: application/json' \
  -d '{"event":{"detail":{"table":"incident","sys_id":"abc123",
       "sys_updated_on":"2026-07-26 09:15:00"}}}'
```

Replaying the same event twice returns `duplicates: 1`, and still does
after `docker compose restart` — that is the Postgres seen-store rather
than the in-process LRU.

## HTTP surface

The service is a queue consumer; the endpoints exist to operate it.

- `GET /v1/inbound/health` — which source and seen-store were wired
- `POST /v1/inbound/drain` — run one drain, return the tally
- `POST /v1/inbound/replay` — inject one event, bypassing the queue

## Tests

```bash
uv run pytest services/southbound-events -q
```

# ServiceNow webhooks

ServiceNow touches **both** webhook concepts in this platform, so keep them
distinct:

1. **Inbound events** — the instance pushes incident/alert events *in*. That is
   the `ingest_events` lane via the client's AWS ingress; it is documented
   separately in [events.md](./events.md), not here.
2. **Outbound delivery** — the platform signs and POSTs a ServiceNow run's result
   (`EventEnvelope`) *out* to a subscriber. This is `northbound-webhooks`.
3. **Webhook → Enterprise Memory sink** — a receiver that runs delivered records
   through the governed ingestion pipeline. Works for ServiceNow because it
   declares a `sync_kb` ingestion corpus.

This doc covers (2) and (3).

## Full path — ServiceNow result out to a subscriber (and into memory)

```
run (list_* / sync_kb)  OR  inbound event (ingest_events)
  │  cf.results.servicenow            (or via southbound-events for inbound)
  ▼
northbound-events         ── results bridge republishes as a tenant EventEnvelope
  │  cf.events.{tenant}.servicenow
  ▼
northbound-webhooks       ── matches subscriptions, signs (signing.py:68), retries, DLQ
  │  POST <subscriber-url>
  │  headers: X-CF-Signature: v1=<hmac>, X-CF-Timestamp, X-CF-Event-Id
  ▼
subscriber verifies  HMAC-SHA256(secret, "{timestamp}." + body)
  │
  └── (optional) subscriber = ingestion-webhook-sink   POST /hooks/cf
        ▼
      webhook_sink.receive()  (webhook_sink.py:776) ── verify sig, map records
        │                        ingests only sync_kb (the declared corpus);
        │                        KB body `text` is inline (no fetch_capability)
        ▼
      backfill_workflow → parse HTML → chunk → DLP → Enterprise Memory
```

## How a ServiceNow run/event becomes an outbound delivery

```
run (list_* / sync_kb) OR inbound event (ingest_events)
   ─▶ cf.results.servicenow / southbound-events
      ─▶ northbound-events ─▶ cf.events.{tenant}.servicenow
         ─▶ northbound-webhooks (match subscriptions, sign, retry, DLQ)
            ─▶ HMAC POST to subscriber URL
```

## Outbound delivery (`northbound-webhooks`)

Service: `northbound-webhooks` (`http://localhost:8083`, env prefix
`CF_WEBHOOKS_`). Admin API (`app.py`):

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/webhooks/subscriptions` | Create (returns the secret **once**). |
| `GET` | `/v1/webhooks/subscriptions` | List (never returns secrets). |
| `GET` | `/v1/webhooks/subscriptions/{id}` | Read one. |
| `DELETE` | `/v1/webhooks/subscriptions/{id}` | Remove. |
| `GET` | `/v1/webhooks/dead-letter` | List exhausted deliveries. |
| `GET` | `/v1/webhooks/health` | Readiness. |

### Subscribe to ServiceNow events

```bash
curl -s -X POST http://localhost:8083/v1/webhooks/subscriptions \
  -H 'content-type: application/json' \
  -d '{
    "tenant_id": "dev",
    "connector": "servicenow",
    "capability": "sync_kb",
    "url": "https://my-service.example.com/hooks/snow"
  }'
```

`connector` / `capability` are optional filters. Omitting `capability` delivers
all of the tenant's ServiceNow events, including normalised `ingest_events`
(incident/alert) events. `secret` is optional; when omitted the server returns a
generated 256-bit token **once**.

### Verifying deliveries (HMAC-SHA256)

Headers: `X-CF-Signature: v1=<hex>`, `X-CF-Timestamp`, `X-CF-Event-Id`,
`X-CF-Delivery-Id`. Scheme:
`sig = HMAC-SHA256(secret, f"{timestamp}." + body).hexdigest()`. The timestamp is
inside the MAC so a captured body cannot be replayed once the skew window
(default 300s) closes. Reference verifier:
`northbound_webhooks/signing.py::verify_signature`.

```python
import hmac, time
from hashlib import sha256

def verify(secret: bytes, body: bytes, ts: str, sig: str, tol: int = 300) -> None:
    assert sig.startswith("v1=")
    t = int(ts)
    assert abs(int(time.time()) - t) <= tol
    expected = hmac.new(secret, f"{t}.".encode() + body, sha256).hexdigest()
    assert hmac.compare_digest(sig[3:], expected)
```

Non-2xx responses are retried with backoff and dead-lettered on exhaustion
(`GET /v1/webhooks/dead-letter`).

## Webhook → Enterprise Memory sink

The `ingestion-webhook-sink` accepts the signed `EventEnvelope` and runs the
records through the **same** governed pipeline the scheduled lane runs (chunking,
DLP, classification, citations, replace-on-`doc_id`).

```
cf.events.* ─▶ northbound-webhooks ─▶ POST /hooks/cf ─▶ ingestion-webhook-sink
                                                          │ verify HMAC
                                                          │ map records (record_from_raw)
                                                          ▼ backfill_workflow ─▶ Enterprise Memory
```

Important for ServiceNow: the sink only ingests events whose capability declares
an **ingestion corpus**. ServiceNow declares one for **`sync_kb`** (corpus
`kb_knowledge`) — so `sync_kb` deliveries ingest, while `list_incidents` /
`list_changes` / `ingest_events` deliveries return `200 {"status":"ignored"}`
(no corpus). Unlike S3, the KB body (`text`) rides inline in the record, so no
per-object fetch is needed (ServiceNow declares no `fetch_capability`).

### Enable it locally

```bash
echo "CF_WEBHOOK_SINK_SECRET=$(openssl rand -hex 32)" >> deploy/local/.env
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh
# create a subscription whose secret == CF_WEBHOOK_SINK_SECRET, pointing at:
#   http://ingestion-webhook-sink:8093/hooks/cf  (compose-internal; no host port)
```

Key env (prefix `CF_INGEST_SINK_`): `CF_INGEST_SINK_SECRET` (required, must equal
the subscription secret), `CF_INGEST_SINK_CORPUS_SUFFIX` (default `-webhook`),
`CF_INGEST_MEMORY_BACKEND` (`inmemory`|`cognee`). Full contract:
[`docs/connectors/sink_webhook.md`](../sink_webhook.md).

### Receiver status-code contract

| Response | Meaning | Sender action |
|---|---|---|
| `200 {"status":"ingested"}` | Finished within the sync budget. | done |
| `200 {"status":"ignored"}` | Nothing to ingest (no corpus, empty/failed run). | done (no retry) |
| `200 {"status":"duplicate"}` | Event id already done/in flight. | done |
| `202 {"status":"accepted"}` | Still running; outcome on `/statusz`. | done |
| `401` | Bad/absent signature. | retry → DLQ |
| `503` | Ingest failed within the budget. | retry |

For the actual memory sync details (workflow, cursor, backend), see
[ingestion.md](./ingestion.md).

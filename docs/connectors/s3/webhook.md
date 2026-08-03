# S3 webhooks

There are two distinct "webhook" concepts, and S3 uses them differently from a
vendor push connector:

1. **Outbound delivery** — the platform signs and POSTs an S3 run's result
   (`EventEnvelope`) to a subscriber URL. This is `northbound-webhooks`.
2. **Webhook → Enterprise Memory sink** — a special receiver that takes those
   signed deliveries and runs their records through the governed ingestion
   pipeline. This is `ingestion-webhook-sink`.

S3 has **no inbound `WEBHOOK`-mode capability** (it is a batch object store, not
an event source), so there is no "S3 sends us a webhook" path. Instead, an S3
run's output can be *delivered outward* as a webhook.

## Full path — S3 run result out to a subscriber (and into memory)

```
S3 run  aws-s3/sync_objects  (list_objects / sync_objects)
  │  cf.results.aws-s3
  ▼
northbound-events         ── results bridge republishes as a tenant EventEnvelope
  │  cf.events.{tenant}.aws-s3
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
        │                        fetch each body via fetch_capability = get_object
        ▼
      backfill_workflow → parse → chunk → DLP → Enterprise Memory
```

## How an S3 run becomes an event

```
S3 run (list_objects / sync_objects) ─▶ cf.results.aws-s3
   ─▶ northbound-events (results bridge) ─▶ cf.events.{tenant}.aws-s3
      ─▶ northbound-webhooks (matches subscriptions, signs, retries, DLQ)
         ─▶ HMAC POST to subscriber URL
```

The event `payload` carries the run's raw records and provenance — but **not**
object bodies (Kafka is bounded; a large object would exceed the event cap).

## Outbound delivery (`northbound-webhooks`)

Service: `northbound-webhooks` (`http://localhost:8083`, env prefix
`CF_WEBHOOKS_`). Admin API (`app.py`):

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/webhooks/subscriptions` | Create a subscription (returns the secret **once**). |
| `GET` | `/v1/webhooks/subscriptions` | List (never returns secrets). |
| `GET` | `/v1/webhooks/subscriptions/{id}` | Read one. |
| `DELETE` | `/v1/webhooks/subscriptions/{id}` | Remove. |
| `GET` | `/v1/webhooks/dead-letter` | List DLQ entries (exhausted deliveries). |
| `GET` | `/v1/webhooks/health` | Readiness (+ whether a delivery consumer is wired). |

### Create a subscription for S3 events

```bash
curl -s -X POST http://localhost:8083/v1/webhooks/subscriptions \
  -H 'content-type: application/json' \
  -d '{
    "tenant_id": "dev",
    "connector": "aws-s3",
    "capability": "sync_objects",
    "url": "https://my-service.example.com/hooks/s3"
  }'
```

`connector` and `capability` are optional filters — omit them to receive all of
the tenant's events. `secret` is optional; when omitted the server generates a
256-bit token and returns it **once** in the create response
(`SubscriptionCreated.secret`). Store it — reads never return it again.

### Verifying deliveries (HMAC-SHA256)

The sender signs the exact bytes on the wire (`signing.py`). Headers:

| Header | Value |
|---|---|
| `X-CF-Signature` | `v1=<hex HMAC-SHA256>` |
| `X-CF-Timestamp` | integer seconds (UTC) |
| `X-CF-Event-Id` | event id |
| `X-CF-Delivery-Id` | per-attempt delivery id |

Scheme: `sig = HMAC-SHA256(secret, f"{timestamp}." + body).hexdigest()`. The
timestamp is inside the MAC so a captured body cannot be replayed once the skew
window (default 300s) closes. Verify like this:

```python
import hmac, time
from hashlib import sha256

def verify(secret: bytes, body: bytes, ts_header: str, sig_header: str,
           tolerance: int = 300) -> None:
    assert sig_header.startswith("v1=")
    ts = int(ts_header)
    assert abs(int(time.time()) - ts) <= tolerance          # reject replays
    expected = hmac.new(secret, f"{ts}.".encode() + body, sha256).hexdigest()
    assert hmac.compare_digest(sig_header[3:], expected)     # constant-time
```

A reference verifier ships in `northbound_webhooks/signing.py::verify_signature`.

### Delivery semantics

Non-2xx responses are retried with backoff and dead-lettered on exhaustion
(inspect `GET /v1/webhooks/dead-letter`). Each attempt has a small per-attempt
timeout, so a subscriber should acknowledge fast and do slow work out of band.

## Webhook → Enterprise Memory sink (`ingestion-webhook-sink`)

A plain subscriber gets records but throws away the platform's governance
(chunking, DLP, classification, citations, ACL, replace-on-`doc_id`). The
`ingestion-webhook-sink` is a receiver that keeps all of it: it accepts the
signed `EventEnvelope` and runs the records through the **same** pipeline the
scheduled ingestion lane runs (`webhook_sink.py`).

```
cf.events.*  ─▶ northbound-webhooks ─▶ POST /hooks/cf ─▶ ingestion-webhook-sink
                                                            │ verify HMAC
                                                            │ map records (record_from_raw)
                                                            │ hydrate bodies via fetch_capability
                                                            ▼ backfill_workflow ─▶ Enterprise Memory
```

Why it exists for S3 specifically: the event carries object *metadata*, not
bytes. The sink fetches each object body itself through the connector's declared
`fetch_capability` — which for S3 is **`get_object`** (see the manifest's
`IngestionSpec`, and [ingestion.md](./ingestion.md)). So object size never bounds
whether a document can be ingested via this path.

### Enable it locally

Off by default; needs a shared secret and a subscription pointing at it
(`deploy/local/README.md`):

```bash
# 1) set the shared secret in deploy/local/.env (min 32 chars)
#    CF_WEBHOOK_SINK_SECRET must equal the subscription's `secret`
echo "CF_WEBHOOK_SINK_SECRET=$(openssl rand -hex 32)" >> deploy/local/.env

# 2) bring the stack up with the sink enabled
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh

# 3) create a subscription whose secret == CF_WEBHOOK_SINK_SECRET, pointing at:
#    http://ingestion-webhook-sink:8093/hooks/cf   (compose-internal; no host port)
```

Key env (prefix `CF_INGEST_SINK_`, from `webhook_sink.py`):

| Var | Default | Purpose |
|---|---|---|
| `CF_INGEST_SINK_SECRET` | — (required) | HMAC secret; must equal the subscription secret. Receiver refuses to boot without it. |
| `CF_INGEST_SINK_PATH` | `/hooks/cf` | Receiver path. |
| `CF_INGEST_SINK_CORPUS_SUFFIX` | `-webhook` | Appended to the connector's corpus so this lane's docs don't race the scheduled lane. Set `""` to converge. |
| `CF_INGEST_SINK_HYDRATE` | `1` | Fetch bodies the event didn't carry (needs control-plane + Vault). `0` = ingest only inline bodies. |
| `CF_INGEST_SINK_SYNC_BUDGET_S` | `8` | Await this long, then `202` and finish in background (under the sender's 10s attempt timeout). |
| `CF_INGEST_SINK_PAGE_BYTES` | `8 MiB` | Body bytes accumulated per upsert. |
| `CF_INGEST_MEMORY_BACKEND` | `inmemory` | Terminal store (`inmemory` or `cognee`); honoured identically to the lane. |

### Receiver status-code contract

The sender retries on non-2xx, so the status decides retry behaviour
(`webhook_sink.py`):

| Response | Meaning | Sender action |
|---|---|---|
| `200 {"status":"ingested"}` | Finished within the sync budget, full counts. | done |
| `200 {"status":"ignored"}` | Well-formed but nothing to ingest (failed run, empty records, no ingestion corpus). | done (no retry) |
| `200 {"status":"duplicate"}` | This event id is already done or in flight. | done |
| `202 {"status":"accepted"}` | Still running; receiver owns it now, outcome goes to `/statusz`. | done |
| `401` | Bad/absent signature. | retry → DLQ (config error a human must fix) |
| `503` | Ingest failed within the budget (e.g. transient memory outage). | retry (durable) |

Observability: `GET /healthz`, `GET /readyz` (backend + hydrate config), and
`GET /statusz` (outcomes of accepted deliveries the sender stopped waiting for).

Full design rationale: [`docs/connectors/sink_webhook.md`](../sink_webhook.md).

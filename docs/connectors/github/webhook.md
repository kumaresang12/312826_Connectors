# GitHub webhooks

Scope first, because two things are easy to conflate:

- **GitHub-native webhooks** (a repo POSTing push/PR events to a URL) are **not**
  implemented by this connector. `github` declares no `WEBHOOK`-mode capability
  and no inbound event lane — it is a pull-only REST reader. If you need
  GitHub-native events, that would be a new inbound lane (compare ServiceNow's
  `ingest_events` in `docs/connectors/servicenow/events.md`).
- **Platform outbound webhooks** — the platform can sign and POST a GitHub *run
  result* (`EventEnvelope`) to a subscriber. That is what this doc covers.

## Full path — GitHub run result out to a subscriber

```
GitHub run  github/list_issues  (list_* / get_*)
  │  cf.results.github
  ▼
northbound-events         ── results bridge republishes as a tenant EventEnvelope
  │  cf.events.{tenant}.github
  ▼
northbound-webhooks       ── matches subscriptions, signs (signing.py:68), retries, DLQ
  │  POST <subscriber-url>
  │  headers: X-CF-Signature: v1=<hmac>, X-CF-Timestamp, X-CF-Event-Id
  ▼
subscriber verifies  HMAC-SHA256(secret, "{timestamp}." + body)   (X-CF-*, not GitHub's X-Hub-Signature)
  │
  └── (optional) subscriber = ingestion-webhook-sink   POST /hooks/cf
        ▼
      webhook_sink.receive()  (webhook_sink.py:776)
        ▼
      200 {"status": "ignored"}   ── github declares no ingestion corpus (see ingestion.md)
```

## How a GitHub run becomes an outbound delivery

```
run (list_issues / list_commits / …) ─▶ cf.results.github
   ─▶ northbound-events ─▶ cf.events.{tenant}.github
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
| `DELETE` | `/v1/webhooks/subscriptions/{id}` | Remove. |
| `GET` | `/v1/webhooks/dead-letter` | List exhausted deliveries. |
| `GET` | `/v1/webhooks/health` | Readiness. |

### Subscribe to GitHub run events

```bash
curl -s -X POST http://localhost:8083/v1/webhooks/subscriptions \
  -H 'content-type: application/json' \
  -d '{
    "tenant_id": "dev",
    "connector": "github",
    "capability": "list_issues",
    "url": "https://my-service.example.com/hooks/github"
  }'
```

`connector` / `capability` are optional filters. `secret` is optional; when
omitted the server returns a generated 256-bit token **once**.

### Verifying deliveries (HMAC-SHA256)

Headers: `X-CF-Signature: v1=<hex>`, `X-CF-Timestamp`, `X-CF-Event-Id`,
`X-CF-Delivery-Id`. Scheme:
`sig = HMAC-SHA256(secret, f"{timestamp}." + body).hexdigest()`; the timestamp is
inside the MAC so a captured body cannot be replayed after the skew window
(default 300s). Reference verifier: `northbound_webhooks/signing.py`.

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

> This is the platform's own HMAC scheme (`X-CF-*`), **not** GitHub's
> `X-Hub-Signature-256`. A subscriber verifies against the subscription secret,
> not a GitHub webhook secret.

Non-2xx responses are retried with backoff and dead-lettered on exhaustion
(`GET /v1/webhooks/dead-letter`).

## Webhook → Enterprise Memory sink: no-op for GitHub

The `ingestion-webhook-sink` only ingests events whose capability declares an
**ingestion corpus**. GitHub declares **none** (see [ingestion.md](./ingestion.md)),
so a GitHub delivery to the sink returns:

```json
{ "status": "ignored", "reason": "github declares no ingestion corpus for capability 'list_issues'" }
```

That is a deliberate `200` (not an error), so the sender does not retry. To land
GitHub content in Enterprise Memory you would first add an `IngestionSpec` to the
GitHub manifest — see [ingestion.md](./ingestion.md).

Sink design and the full status-code contract:
[`docs/connectors/sink_webhook.md`](../sink_webhook.md).

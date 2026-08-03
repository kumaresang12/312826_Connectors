# retry-orchestrator (A-P2)

Self-healing retry loop for the runtime execution path.

## Why

The runtime worker classifies every run outcome as `ok`,
`retryable_error`, or `terminal_error`:

- `ok` / `retryable_error` → `cf.results.{connector}`
- `terminal_error` → `cf.dlq.{connector}` (with the original request)

Before this service, a `retryable_error` was **one-shot**: it landed on
`cf.results.*`, the console marked the run *failed*, and nothing retried
it. Only *terminal* errors reached the DLQ, and `dlq-replay` is a manual,
operator-triggered replay. Transient failures (rate limits, brief target
outages) died silently.

`retry-orchestrator` closes that loop.

## What it does

1. **Remembers dispatches.** Consumes `cf.runs.{connector}` (its own
   consumer group) and persists each `RunRequest` in a durable side-store
   keyed by `run_id`. The result envelope does not carry the original
   request, so this cache is how a retry is reconstructed.
2. **Reacts to results.** Consumes `cf.results.{connector}`:
   - `ok` / `terminal_error` → evict the cached request.
   - `retryable_error` → decide via a pure policy:
     - attempts remaining → schedule a re-enqueue after **capped
       exponential backoff** (reusing `cf_sdk.retry.RetryPolicy`, full
       jitter), incrementing `attempt`, same `run_id`.
     - attempts exhausted → publish the original request + failure to
       `cf.dlq.{connector}` (same envelope `dlq-replay` understands).
3. **Drains due retries.** A poll loop claims rows whose backoff has
   elapsed and re-publishes them to `cf.runs.{connector}` — so the retry
   survives an orchestrator restart (the schedule lives in Postgres, not
   an in-memory `asyncio.sleep`).

Re-enqueue keeps the same `run_id`, so the console's existing run record
is updated in place (attempt count climbs) rather than forking a new run.

## Config (`CF_RETRY_*`)

| Env | Default | Meaning |
|---|---|---|
| `CF_RETRY_KAFKA_BOOTSTRAP_SERVERS` | `""` | Broker; empty ⇒ in-memory (dev/`--check`). |
| `CF_RETRY_CONNECTORS` | `""` | Comma/space list of connectors to cover. |
| `CF_RETRY_DATABASE_URL` | `None` | Async SQLAlchemy URL; empty ⇒ in-memory store. |
| `CF_RETRY_MAX_ATTEMPTS` | `5` | Total attempts before dead-letter. |
| `CF_RETRY_BASE_DELAY_SECONDS` | `1.0` | Backoff base. |
| `CF_RETRY_MAX_DELAY_SECONDS` | `60.0` | Backoff ceiling. |
| `CF_RETRY_POLL_INTERVAL_SECONDS` | `2.0` | Due-retry drain cadence. |
| `CF_RETRY_ORPHAN_TTL_SECONDS` | `86400` | Evict dispatched rows never resolved. |

## Run

```
python -m retry_orchestrator            # loop
python -m retry_orchestrator --check    # build wiring + exit 0 (healthcheck)
```

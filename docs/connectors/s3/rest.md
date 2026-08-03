# S3 over REST

The northbound REST surface dispatches a capability against a registered
connection and returns a run handle. It is the route for services, scripts, and
the console — anything that is not an LLM agent (that is [MCP](./mcp.md)) or an
event push (that is [webhooks](./webhook.md)).

Service: `northbound-rest` (`http://localhost:8081`, env prefix `CF_NR_`).
Routes: `services/northbound-rest/src/northbound_rest/routes.py`,
`connections_router.py`.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/connections` | Register/update a connection (see [connection.md](./connection.md)). |
| `GET` | `/v1/connections` | List registered connections (secret refs only). |
| `DELETE` | `/v1/connections/{connection_id}` | Deregister a connection. |
| `POST` | `/v1/connections/{connection_id}/actions/{capability}` | Dispatch a run (async, `202`). |
| `GET` | `/v1/runs/{run_id}` | Poll run status + records. |

## Full path — how CF connects to S3 via REST

```
REST client (service / script / console)
  │  POST /v1/connections/{cid}/actions/list_objects
  │  headers: Idempotency-Key, x-cf-principal   body: {"input": {"prefix": "..."}}
  ▼
northbound-rest           ── dispatch_action (routes.py:47) → 202 + RunHandle
  │                          (records are observable via the control-plane run store)
  ▼
scheduler → Kafka topic  cf.runs.aws-s3
  ▼
runtime-worker            ── loads S3Connector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
S3Connector.execute()     ── resolves Vault secrets, optional sts:AssumeRole
  │  (connector.py:514)      calls _Boto3Backend → boto3 → AWS S3
  ▼
records → cf.results.aws-s3 → control-plane run store
  ▲
caller polls GET /v1/runs/{run_id} (routes.py:111) until status is terminal
```

## Dispatch is async: 202 then poll

`POST /v1/connections/{cid}/actions/{cap}` accepts the run and returns `202` with
a `RunHandle`; the caller then polls `GET /v1/runs/{run_id}` for the terminal
status and records.

Requirements:
- **`Idempotency-Key` header is mandatory** — a missing key is a `400`
  (`idempotency_key_required`). Reusing a key dedupes a retried dispatch.
- Body is `ActionRequest`: `{"input": { … }, "deadline": "<ISO-8601>"?}`.
  `input` is capability-specific and only validated as "an object" here; the
  connector's `validate`/`plan` own the schema. `extra` fields are forbidden.

Responses:

| Status | Meaning |
|---|---|
| `202` | Accepted; body is a `RunHandle` with `run_id`, `status`, `created_at`. |
| `400` | Missing/invalid `Idempotency-Key`. |
| `404` | Connection not found. |
| `429` | Scheduler token bucket exhausted for this `(tenant, connector)`; honour `Retry-After`. |

## Examples

### List objects

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/orders-ro/actions/list_objects \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"prefix": "ingest/", "max_keys": 200, "max_events": 50}}'
```

Response (`202`):

```json
{
  "run_id": "run_01H…",
  "status": "pending",
  "tenant": "dev",
  "connection_id": "orders-ro",
  "capability": "list_objects",
  "idempotency_key": "…",
  "created_at": "2026-07-28T03:20:00Z"
}
```

### Get one object

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/orders-ro/actions/get_object \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"key": "ingest/report.pdf", "max_bytes": 1048576}}'
```

### Poll the run

```bash
curl -s http://localhost:8081/v1/runs/run_01H… -H 'x-cf-principal: dev-admin'
```

Terminal response (`RunView`):

```json
{
  "run_id": "run_01H…",
  "status": "succeeded",
  "capability": "list_objects",
  "records": [
    {"key": "ingest/a.txt", "size": 12, "etag": "…", "last_modified": "2026-07-01T10:00:00Z", "storage_class": "STANDARD"}
  ],
  "attempts": 1,
  "finished_at": "2026-07-28T03:20:03Z"
}
```

`get_object` records carry `body_base64` (size-capped by `max_bytes`, default
1 MiB) plus `truncated`, `content_type`, `size`, `etag`, `last_modified`.

## Capability input reference

| Capability | Input fields |
|---|---|
| `list_objects` | `prefix?`, `max_keys?` (1–1000), `max_events?`, `start_after?` |
| `sync_objects` | `prefix?`, `max_keys?`, `max_events?`, `start_after?`, `include_body?`, `max_bytes?` |
| `get_object` | `key` (required), `max_bytes?` (default 1 MiB) |

`include_body=true` on `sync_objects`/`list_objects` hydrates each object's body
inline (a per-object `get_object`) so records carry parseable content; leave it
false for a cheap metadata-only listing.

## Note on record visibility

`northbound-rest`'s own in-memory run registry is not fed back from
`cf.results.*` (a known gap), so its `GET /v1/runs/{id}` may stay `pending` with
no records when run standalone. Records are reliably observable via the
**control plane** run store, which is why the MCP bridge polls the control plane
(see [mcp.md](./mcp.md)). For end-to-end record retrieval, prefer the
control-plane `:execute` + `GET /v1/runs/{id}` path, or the console.

## Direct control-plane dispatch (what MCP uses)

```bash
# 1) find the instance id for this tenant + connector
curl -s "http://localhost:8080/v1/connectors?package_name=aws-s3&tenant_id=dev" \
  -H 'x-cf-principal: dev-admin'

# 2) execute
curl -s -X POST "http://localhost:8080/v1/connectors/<instance_id>:execute" \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{"capability": "get_object", "input": {"key": "ingest/report.pdf"}, "idempotency_key": "…"}'

# 3) poll
curl -s "http://localhost:8080/v1/runs/<run_id>" -H 'x-cf-principal: dev-admin'
```

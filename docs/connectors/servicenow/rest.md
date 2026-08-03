# ServiceNow over REST

The northbound REST surface dispatches a capability against a registered
connection and returns a run handle. It is the route for services, scripts, and
the console.

Service: `northbound-rest` (`http://localhost:8081`, env prefix `CF_NR_`).
Routes: `services/northbound-rest/src/northbound_rest/routes.py`.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/connections` | Register/update a connection (see [connection.md](./connection.md)). |
| `POST` | `/v1/connections/{connection_id}/actions/{capability}` | Dispatch a run (async, `202`). |
| `GET` | `/v1/runs/{run_id}` | Poll run status + records. |

## Full path — how CF connects to ServiceNow via REST

```
REST client (service / script / console)
  │  POST /v1/connections/{cid}/actions/list_incidents
  │  headers: Idempotency-Key, x-cf-principal   body: {"input": {"query": "active=true"}}
  ▼
northbound-rest           ── dispatch_action (routes.py:47) → 202 + RunHandle
  │                          (records are observable via the control-plane run store)
  ▼
scheduler → Kafka topic  cf.runs.servicenow
  ▼
runtime-worker            ── loads ServiceNowConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
ServiceNowConnector.execute()  ── _auth_headers: OAuth token exchange or Basic (connector.py:671)
  │  (connector.py:562)            GET {instance}/api/now/table/incident (offset paging)
  ▼
records → cf.results.servicenow → control-plane run store
  ▲
caller polls GET /v1/runs/{run_id} (routes.py:111) until status is terminal
```

## Dispatch is async: 202 then poll

`POST /v1/connections/{cid}/actions/{cap}` returns `202` with a `RunHandle`; poll
`GET /v1/runs/{run_id}` for the terminal status + records.

Requirements:
- **`Idempotency-Key` header is mandatory** (`400` without it).
- Body is `ActionRequest`: `{"input": { … }, "deadline": "<ISO-8601>"?}`.
- `429` with `Retry-After` when the scheduler token bucket is exhausted.

## Examples

### List incidents (encoded query)

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/itsm-prod/actions/list_incidents \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"query": "active=true^priority=1", "max_events": 50}}'
```

### Get one record

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/itsm-prod/actions/get_record \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"table": "incident", "sys_id": "9c573169c611228700193229fff72400"}}'
```

### Poll the run

```bash
curl -s http://localhost:8081/v1/runs/<run_id> -H 'x-cf-principal: dev-admin'
```

## Capability input reference

| Capability | Input fields |
|---|---|
| `list_incidents` | `query?` (encoded query), `page_size?` (1–10000), `max_events?` |
| `list_changes` | `query?`, `page_size?`, `max_events?` |
| `get_record` | `sys_id` (required), `table?` (defaults to `default_table`) |
| `sync_kb` | `page_size?`, `max_events?` |
| `ingest_events` | inbound only — see [events.md](./events.md) |

`list_*` and `sync_kb` use Table-API offset pagination (`sysparm_offset` +
`sysparm_limit`); a page shorter than `page_size` ends the walk. `sync_kb`
additionally filters `sys_updated_on>{watermark}` and orders ascending so a
resumed run never re-emits the boundary record.

## Note on record visibility

`northbound-rest`'s in-memory run registry is not fed from `cf.results.*`, so its
`GET /v1/runs/{id}` may stay `pending` when run standalone. For reliable record
retrieval use the **control-plane** `:execute` + `GET /v1/runs/{id}` path (what
MCP uses), or the console:

```bash
curl -s "http://localhost:8080/v1/connectors?package_name=servicenow&tenant_id=dev" \
  -H 'x-cf-principal: dev-admin'
curl -s -X POST "http://localhost:8080/v1/connectors/<instance_id>:execute" \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{"capability": "list_incidents", "input": {"query": "active=true"}, "idempotency_key": "…"}'
curl -s "http://localhost:8080/v1/runs/<run_id>" -H 'x-cf-principal: dev-admin'
```

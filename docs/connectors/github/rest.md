# GitHub over REST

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

## Full path — how CF connects to GitHub via REST

```
REST client (service / script / console)
  │  POST /v1/connections/{cid}/actions/list_issues
  │  headers: Idempotency-Key, x-cf-principal   body: {"input": {"state": "open"}}
  ▼
northbound-rest           ── dispatch_action (routes.py:47) → 202 + RunHandle
  │                          (records are observable via the control-plane run store)
  ▼
scheduler → Kafka topic  cf.runs.github
  ▼
runtime-worker            ── loads GitHubConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
GitHubConnector.execute()  ── _headers: optional Bearer PAT from Vault (connector.py:464)
  │  (connector.py:383)        GET api.github.com/repos/{owner}/{repo}/issues
  │                            walks Link header (rel="next"), drops PRs
  ▼
records → cf.results.github → control-plane run store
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

### List open issues

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/cf-repo/actions/list_issues \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"state": "open", "since": "2026-01-01T00:00:00Z", "max_events": 100}}'
```

### List commits on a branch

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/cf-repo/actions/list_commits \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"sha": "main", "since": "2026-06-01T00:00:00Z", "max_events": 100}}'
```

### Get one issue

```bash
curl -s -X POST \
  http://localhost:8081/v1/connections/cf-repo/actions/get_issue \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"input": {"number": 1234}}'
```

### Poll the run

```bash
curl -s http://localhost:8081/v1/runs/<run_id> -H 'x-cf-principal: dev-admin'
```

## Capability input reference

| Capability | Input fields |
|---|---|
| `list_issues` | `state?` (open/closed/all, default all), `since?` (ISO-8601), `per_page?` (default 100), `max_events?` |
| `list_pull_requests` | `state?`, `per_page?`, `max_events?` |
| `list_commits` | `sha?` (branch/ref), `since?`, `per_page?`, `max_events?` |
| `get_issue` | `number` (required, integer; numeric string accepted) |
| `get_repo` | — (owner/repo from the connection) |

Pagination follows the GitHub `Link` header (`rel="next"`) transparently; supply
`max_events` to cap total records. `list_issues` filters out pull requests.

## Note on record visibility

`northbound-rest`'s in-memory run registry is not fed from `cf.results.*`, so its
`GET /v1/runs/{id}` may stay `pending` when run standalone. For reliable record
retrieval use the **control-plane** `:execute` + `GET /v1/runs/{id}` path (what
MCP uses), or the console:

```bash
curl -s "http://localhost:8080/v1/connectors?package_name=github&tenant_id=dev" \
  -H 'x-cf-principal: dev-admin'
curl -s -X POST "http://localhost:8080/v1/connectors/<instance_id>:execute" \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{"capability": "list_issues", "input": {"state": "open"}, "idempotency_key": "…"}'
curl -s "http://localhost:8080/v1/runs/<run_id>" -H 'x-cf-principal: dev-admin'
```

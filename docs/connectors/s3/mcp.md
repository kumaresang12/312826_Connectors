# S3 over MCP

MCP exposes selected S3 capabilities as agent-callable tools. The agent never
talks to S3 directly: a `tools/call` is dispatched through the control plane,
run on Kafka by `runtime-worker`, and the records are polled back and returned
synchronously to the caller.

Service: `northbound-mcp` (`http://localhost:8084`, env prefix `CF_MCP_`).

## Tool names

Tools are named `<connector>__<capability>` (`catalog.py`), so S3 surfaces as:

| MCP tool | Capability | Notes |
|---|---|---|
| `aws-s3__list_objects` | `list_objects` | Paginated metadata listing. |
| `aws-s3__sync_objects` | `sync_objects` | Resumable incremental listing. |
| `aws-s3__get_object` | `get_object` | Fetch one object body + metadata. |

A legacy `aws-s3.list_objects` (dot) alias resolves for `tools/call` during the
deprecation cycle, but `tools/list` only advertises the `__` form.

## Exposure is opt-in and read-only

Nothing is exposed by default. The operator names each
`(connector, tenant, connections, capabilities)` rule in the `CF_MCP_EXPOSURE`
env var (a JSON array), and the tool's title/description are read from the
published manifest (`exposure.py`). Two guardrails always apply, even to
explicitly named capabilities (`rejection_reason`):

- **Mode**: `webhook` and `stream` modes are rejected (no request/response shape).
- **Classification**: `write`, `action`, `event` are rejected — MCP is read-only.

All three S3 capabilities are `BATCH` / `REQUEST_RESPONSE` reads, so all three
are eligible once an operator lists them.

### Example `CF_MCP_EXPOSURE`

```json
[
  {
    "connector": "aws-s3",
    "tenant": "dev",
    "connections": "orders-ro",
    "capabilities": ["list_objects", "sync_objects", "get_object"]
  }
]
```

`connections` is a single connection name, or a comma-list when more than one is
exposed (the agent then selects with a `connection` handle). The connection must
already exist in the control plane (see [connection.md](./connection.md)).

## Full path — how CF connects to S3 via MCP

```
Agent (LLM)
  │  MCP tools/call  { name: "aws-s3__get_object", arguments: {key: "..."} }
  ▼
northbound-mcp            ── looks up tool in ToolCatalog (operator allowlist)
  │                          strips `connection` handle, builds a RunRequest
  ▼
ControlPlaneBridgeDispatcher   (control_plane_dispatch.py:91)
  │  GET  /v1/connectors?package_name=aws-s3&tenant_id=<t>   (pick instance)
  │  POST /v1/connectors/{instance_id}:execute
  ▼
control-plane-api → scheduler → Kafka topic  cf.runs.aws-s3
  ▼
runtime-worker            ── loads S3Connector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
S3Connector.execute()     ── resolves Vault secrets, optional sts:AssumeRole
  │  (connector.py:514)      calls _Boto3Backend → boto3 → AWS S3
  ▼
records → cf.results.aws-s3 → control-plane run store
  ▲
northbound-mcp polls GET /v1/runs/{run_id} until terminal, returns records
```

Key points:
- The dispatcher is **whitelist-first**: a `(tenant, connector)` with no mapped
  connection returns `CapabilityNotExposed`.
- `connection` in the tool arguments is *routing* metadata; it is stripped
  before the input is forwarded to `:execute`.
- It bridges through the **control plane** (not northbound-rest) because the
  control-plane run store is the only place records are observable over HTTP —
  its results consumer updates the run from `cf.results.*`.
- The call is synchronous to the agent but async underneath: the dispatcher
  polls `GET /v1/runs/{run_id}` up to `timeout_seconds`, returning `Timeout` if
  the run never reaches a terminal status.

## Example tool arguments

`aws-s3__list_objects`:

```json
{ "prefix": "ingest/", "max_keys": 200, "max_events": 50, "start_after": "ingest/2024/" }
```

`aws-s3__get_object`:

```json
{ "key": "ingest/report.pdf", "max_bytes": 1048576 }
```

`aws-s3__sync_objects` (resumable; usually driven by a schedule, but callable):

```json
{ "prefix": "ingest/", "max_events": 500 }
```

For multi-connection tenants, add the routing handle:

```json
{ "connection": "orders-ro", "key": "ingest/report.pdf" }
```

## Selection & error outcomes

`_select_instance` (`control_plane_dispatch.py`) resolves which connection runs:

| Situation | Outcome |
|---|---|
| `connection` arg present, matches a handle/name for this tenant+connector | use it |
| absent + exactly one exposed connection | use it |
| absent + >1 exposed | `ConnectionHandleRequired` (lists valid handles) |
| `connection` arg matches nothing | `ConnectionNotFound` |
| tenant+connector not mapped at all | `CapabilityNotExposed` |

A failed `DispatchResult` becomes a `TOOL_DISPATCH_FAILED` JSON-RPC error (not
an HTTP 5xx).

## Audit

The dispatcher sends `x-cf-principal: spiffe://mcp/aws-s3/<capability>` on the
control-plane call, which drives the `mcp.tool.invoked` audit row surfaced on the
console's MCP Invocations tab.

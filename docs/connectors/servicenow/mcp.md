# ServiceNow over MCP

MCP exposes ServiceNow's **read** capabilities as agent-callable tools. The
dispatch path is identical to every connector: `tools/call` → control plane →
`cf.runs.servicenow` → `runtime-worker` → `ServiceNowConnector` → Table API, with
records polled back and returned to the caller.

Service: `northbound-mcp` (`http://localhost:8084`, env prefix `CF_MCP_`).

## Tool names

Tools are named `<connector>__<capability>`:

| MCP tool | Capability | Exposable? |
|---|---|---|
| `servicenow__list_incidents` | `list_incidents` | ✅ |
| `servicenow__list_changes` | `list_changes` | ✅ |
| `servicenow__get_record` | `get_record` | ✅ |
| `servicenow__sync_kb` | `sync_kb` | ✅ |
| `servicenow__ingest_events` | `ingest_events` | ❌ rejected |

`ingest_events` is `WEBHOOK` mode + `EVENT` classification, both of which the
exposure guard rejects (`exposure.py`: `UNSAFE_MODES`, `UNSAFE_CLASSIFICATIONS`).
It is an **inbound** lane, not an agent-callable tool — see [events.md](./events.md).

## Exposure is opt-in and read-only

Nothing is exposed by default. The operator lists each
`(connector, tenant, connections, capabilities)` rule in `CF_MCP_EXPOSURE`
(JSON), and titles/descriptions come from the published manifest. Example:

```json
[
  {
    "connector": "servicenow",
    "tenant": "dev",
    "connections": "itsm-prod",
    "capabilities": ["list_incidents", "list_changes", "get_record", "sync_kb"]
  }
]
```

Even if a rule *named* `ingest_events`, it would be dropped with a warning at
catalog build.

## Full path — how CF connects to ServiceNow via MCP

```
Agent (LLM)
  │  MCP tools/call  { name: "servicenow__list_incidents", arguments: {query: "active=true"} }
  ▼
northbound-mcp            ── looks up tool in ToolCatalog (operator allowlist)
  │                          strips `connection` handle, builds a RunRequest
  ▼
ControlPlaneBridgeDispatcher   (control_plane_dispatch.py:91)
  │  GET  /v1/connectors?package_name=servicenow&tenant_id=<t>   (pick instance)
  │  POST /v1/connectors/{instance_id}:execute
  ▼
control-plane-api → scheduler → Kafka topic  cf.runs.servicenow
  ▼
runtime-worker            ── loads ServiceNowConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
ServiceNowConnector.execute()  ── _auth_headers: OAuth token exchange or Basic (connector.py:671)
  │  (connector.py:562)            GET {instance}/api/now/table/incident (offset paging)
  ▼
records → cf.results.servicenow → control-plane run store
  ▲
northbound-mcp polls GET /v1/runs/{run_id} until terminal, returns records
```

The dispatcher is whitelist-first, strips the routing `connection` arg before
forwarding, bridges through the control plane (only place records are HTTP-
observable), and polls to completion. Failures become `TOOL_DISPATCH_FAILED`.

## Example tool arguments

`servicenow__list_incidents` / `servicenow__list_changes`:

```json
{ "query": "active=true^priority=1", "max_events": 100, "page_size": 100 }
```

`query` is a ServiceNow **encoded query** string. `servicenow__get_record`:

```json
{ "table": "incident", "sys_id": "9c573169c611228700193229fff72400" }
```

`servicenow__sync_kb` (resumable; usually scheduled, but callable):

```json
{ "max_events": 500 }
```

Multi-connection tenants add a routing handle: `{ "connection": "itsm-prod", … }`.

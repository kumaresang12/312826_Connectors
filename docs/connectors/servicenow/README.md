# ServiceNow connector

The `servicenow` connector is the **API-tool (P1) lane reference
implementation** with an added **inbound event lane (L2)**. It reads ITSM /
Knowledge data via the Table API, syncs the Knowledge Base into Enterprise
Memory, and accepts incident/alert events pushed from the instance.

Source: [`connectors/servicenow/src/cf_connector_servicenow/connector.py`](../../../connectors/servicenow/src/cf_connector_servicenow/connector.py)
· Package README: [`connectors/servicenow/README.md`](../../../connectors/servicenow/README.md)

| Fact | Value |
|---|---|
| Entry-point / connector name | `servicenow` (`connector_framework.plugins`) |
| Package (wheel) | `cf-connector-servicenow` (dir `connectors/servicenow/`) |
| Manifest `name` | `servicenow`, version `0.3.0` |
| Auth model | OAuth2 (client-credentials / password) **or** HTTP Basic — `auth_mode` |
| Runtime topic | `cf.runs.servicenow` → `cf.results.servicenow` (DLQ `cf.dlq.servicenow`) |
| Inbound events | `cf.events.{tenant}.servicenow` via `southbound-events` |
| MCP tool prefix | `servicenow__<capability>` |

## Documentation index

| Doc | What it covers |
|---|---|
| [connection.md](./connection.md) | Config fields, OAuth vs Basic auth, secrets, Vault paths, registration. |
| [mcp.md](./mcp.md) | Exposing the read capabilities as MCP tools. |
| [rest.md](./rest.md) | Driving reads over the northbound REST action API. |
| [events.md](./events.md) | The **inbound** `ingest_events` lane (incidents + EM alerts via the client's AWS ingress → `southbound-events`). |
| [webhook.md](./webhook.md) | Outbound HMAC webhooks for run results + the webhook → Enterprise Memory sink. |
| [ingestion.md](./ingestion.md) | Syncing the Knowledge Base (`kb_knowledge`) into Enterprise Memory. |

## Capabilities

| Capability | Mode | Classification | Traits | Summary | MCP tool? |
|---|---|---|---|---|---|
| `list_incidents` | `BATCH` | (read) | `PAGINATION` | Page the `incident` table; optional encoded `query` + `max_events`. | ✅ |
| `list_changes` | `BATCH` | (read) | `PAGINATION` | Page the `change_request` table. | ✅ |
| `get_record` | `REQUEST_RESPONSE` | (read) | — | Fetch one record by `sys_id` from a table (defaults to `default_table`). | ✅ |
| `sync_kb` | `BATCH` | (read) | `PAGINATION` | **Resumable** KB sync; checkpoints `sys_updated_on` per page. The ingestion lane. | ✅ |
| `ingest_events` | `WEBHOOK` | `EVENT` | — | **Inbound**: normalise incident changes + EM alerts pushed from the instance. No outbound creds. | ❌ (see [events.md](./events.md)) |

`discover(config)` returns a **static** catalog (Incident, ChangeRequest,
KnowledgeArticle, InboundEvent) — the contract's `discover` carries no
`RunContext`, so it cannot resolve Vault secrets for a live probe.

## The routes into and out of ServiceNow

```
 Agent ── tools/call ─────────▶┐
 REST  ── POST .../actions ────┤  control-plane / scheduler ─▶ cf.runs.servicenow
                               │       runtime-worker ── ServiceNowConnector ── Table API (OAuth/Basic)
                               │            │
                               │            ▼ cf.results.servicenow ─▶ northbound-events ─▶ cf.events.*
                               │                                             │
                               │                          ┌──────────────────┴──────────────┐
                               │                          ▼                                  ▼
                               │                northbound-webhooks              webhook→memory sink
                               │
 ServiceNow instance ── incident/alert push ─▶ CLIENT AWS (API GW→EventBridge→SQS)
        │
        ▼  southbound-events (dedup) ─▶ northbound-events ─▶ cf.events.{tenant}.servicenow
```

| Route | Direction | Trigger | Doc |
|---|---|---|---|
| MCP | outbound read | Agent `tools/call` | [mcp.md](./mcp.md) |
| REST | outbound read | `POST /v1/connections/{id}/actions/{cap}` | [rest.md](./rest.md) |
| Inbound events | **inbound** | Instance push → client AWS → `southbound-events` | [events.md](./events.md) |
| Outbound webhook | outbound push | Run result → `cf.events.*` → subscription | [webhook.md](./webhook.md) |
| Ingestion | outbound read | Schedule / trigger on `sync_kb` | [ingestion.md](./ingestion.md) |

## Full path — the shared read lane (MCP and REST)

Both the MCP and REST routes converge on the same control-plane → Kafka → worker
→ plugin execution. The trigger differs; everything below the dispatcher is
identical.

```
Agent (tools/call)  ─┐
REST (POST .../actions)─┤
                     ▼
northbound-mcp / northbound-rest   ── build a RunRequest
  │                                   (MCP: ControlPlaneBridgeDispatcher, control_plane_dispatch.py:91)
  ▼
control-plane-api → scheduler → Kafka topic  cf.runs.servicenow
  ▼
runtime-worker            ── loads ServiceNowConnector plugin (worker.py:113,135)
  │                          runs Executor: validate → plan → execute → checkpoint
  ▼
ServiceNowConnector.execute()  ── _auth_headers: OAuth token exchange or Basic (connector.py:671)
  │  (connector.py:562)            GET {instance}/api/now/table/{table} (offset paging)
  ▼
records → cf.results.servicenow → control-plane run store
  ▲
caller polls GET /v1/runs/{run_id} until terminal, then reads records
```

Per-route detail: [mcp.md](./mcp.md), [rest.md](./rest.md). The **inbound** event
lane is different — see [events.md](./events.md).

## Error taxonomy

HTTP status → SDK taxonomy (ADR-0003), `_classify_http`:

| HTTP | SDK error | Runtime |
|---|---|---|
| `429` | `RateLimitedError` | retry |
| `401`, `403` | `AuthError` | DLQ |
| `404` | `NotFoundError` | DLQ |
| `5xx` | `TransientTargetError` | retry |
| other `4xx` | `TerminalError` | DLQ |

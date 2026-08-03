# AWS S3 connector

The `aws-s3` connector is the **cloud SDK (P4) lane reference implementation**.
It lists and reads objects under a bucket/prefix through an **STS-assumed IAM
role** (no static keys on the wire) and implements the canonical 9-method
runtime contract.

Source: [`connectors/s3/src/cf_connector_s3/connector.py`](../../../connectors/s3/src/cf_connector_s3/connector.py)
· Package README: [`connectors/s3/README.md`](../../../connectors/s3/README.md)

| Fact | Value |
|---|---|
| Entry-point / connector name | `aws-s3` (`connector_framework.plugins`) |
| Package (wheel) | `cf-connector-s3` (dir `connectors/s3/`) |
| Manifest `name` | `aws-s3`, version `0.1.0` |
| Auth model | AWS STS (base keys → `sts:AssumeRole` → short-lived creds) |
| Runtime topic | `cf.runs.aws-s3` → `cf.results.aws-s3` (DLQ `cf.dlq.aws-s3`) |
| MCP tool prefix | `aws-s3__<capability>` |

> The connector's manifest name and entry-point name are both `aws-s3`. Some
> older docs (e.g. `docs/connectors/connector_credentials.md`) use the shorthand label
> `s3`; the authoritative wire name used by the runtime, Kafka topics, and MCP
> tools is `aws-s3`.

## Documentation index

| Doc | What it covers |
|---|---|
| [connection.md](./connection.md) | Config fields, secrets, Vault paths, the STS auth handshake, and how to register a connection (REST + control-plane). |
| [mcp.md](./mcp.md) | Exposing S3 capabilities as MCP tools and the `tools/call` → runtime path. |
| [rest.md](./rest.md) | Driving S3 synchronously over the northbound REST action API. |
| [webhook.md](./webhook.md) | Outbound HMAC webhooks for S3 run results, and the webhook → Enterprise Memory sink. |
| [ingestion.md](./ingestion.md) | Syncing an S3 bucket/prefix into Enterprise Memory (backfill/delta lane). |

## Capabilities

| Capability | Mode | Traits | Summary | Resumable |
|---|---|---|---|---|
| `list_objects` | `BATCH` | `PAGINATION` | Walk a bucket/prefix and emit object metadata. Honours `start_after`, `max_keys`, `max_events`. | No |
| `sync_objects` | `BATCH` | `PAGINATION` | Incremental listing — emits objects with `LastModified` after the persisted watermark; checkpoints `{continuation_token, last_modified}` per page. The ingestion lane. | **Yes** |
| `get_object` | `REQUEST_RESPONSE` | — | Fetch one object's body (base64, size-capped by `max_bytes`, default 1 MiB) + metadata by `key`. | N/A |

`discover(config)` returns a **static** catalog describing the configured
bucket/prefix — the contract's `discover` carries no `RunContext`, so it cannot
resolve Vault-held credentials for a live probe. A real bucket walk belongs on
`list_objects` / `sync_objects`, which do receive a context + secret resolver.

## The four ways to reach S3

All four routes converge on the **same plugin execution** in `runtime-worker`;
they differ only in trigger and transport.

```
                                     ┌───────────────────────────────┐
 Agent (LLM) ── tools/call ─────────▶│                               │
 REST client ── POST .../actions ───▶│  control-plane / scheduler    │
                                     │        │                      │
                                     │        ▼   Kafka cf.runs.aws-s3│
                                     │   runtime-worker ── S3Connector│──▶ boto3 ──▶ AWS S3
                                     │        │                      │
                                     │        ▼   cf.results.aws-s3   │
                                     └────────┼──────────────────────┘
                                              │
                    ┌─────────────────────────┼─────────────────────────┐
                    ▼                          ▼                         ▼
          control-plane run store     northbound-events           (ingestion lane
          (records readable          → cf.events.* → webhooks       reads the plugin
           over HTTP)                  → webhook→memory sink         directly, no bus)
```

| Route | Trigger | Sync/async | Typical use | Doc |
|---|---|---|---|---|
| **MCP** | Agent `tools/call` | Sync (poll to completion) | LLM/agent reads S3 metadata or one object | [mcp.md](./mcp.md) |
| **REST** | `POST /v1/connections/{id}/actions/{cap}` | Async (202 + poll `GET /v1/runs/{id}`) | Services / scripts / the console | [rest.md](./rest.md) |
| **Webhook** | Run result → `cf.events.*` → subscription | Push (HMAC POST) | Notify an external system; or fan into memory | [webhook.md](./webhook.md) |
| **Ingestion** | Schedule / on-demand trigger | Durable workflow | Sync a bucket into Enterprise Memory | [ingestion.md](./ingestion.md) |

## Full path — the shared run lane (MCP and REST)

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
caller polls GET /v1/runs/{run_id} until terminal, then reads records
```

Per-route detail: [mcp.md](./mcp.md), [rest.md](./rest.md).

## Error taxonomy

AWS/botocore error codes map onto the SDK taxonomy (ADR-0003), which decides
retry vs DLQ (`connector.py` `_raise_for_aws`):

| AWS code | SDK error | Runtime |
|---|---|---|
| `Throttling*`, `SlowDown`, `RequestLimitExceeded` | `RateLimitedError` | retry |
| `RequestTimeout`, `InternalError`, `ServiceUnavailable`, 5xx, endpoint errors | `TransientTargetError` | retry |
| `AccessDenied*`, `InvalidClientTokenId`, `ExpiredToken*`, `SignatureDoesNotMatch` | `AuthError` | DLQ |
| `NoSuchBucket`, `NoSuchKey` | `NotFoundError` | DLQ |
| everything else | `TerminalError` | DLQ |

## Local development

The connector talks to any S3-compatible endpoint. For a laptop stack, point
`endpoint_url` at MinIO/LocalStack; for real AWS leave it empty. The local
compose harness (`deploy/local/`) runs the control plane, scheduler,
runtime-worker, MCP, REST, webhooks, and (optionally) the memory sink — see
[`deploy/local/README.md`](../../../deploy/local/README.md).

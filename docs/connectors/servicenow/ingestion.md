# ServiceNow → Enterprise Memory ingestion

The ingestion lane syncs the ServiceNow **Knowledge Base** (`kb_knowledge`) into
Enterprise Memory. It drives the resumable `sync_kb` capability, parses each
article's HTML body, chunks, DLP-scans, classifies, and upserts.

Service: `ingestion` (`services/ingestion/`). The lane calls the connector plugin
directly (no Kafka run) — the connector is the `Source` at the ingestion
boundary.

## Full path — Knowledge Base into Enterprise Memory

```
trigger: python -m ingestion --trigger --connector servicenow --corpus kb_knowledge --tenant <t>
  │        (or a Temporal Schedule, or POST /v1/trigger on :8092)
  ▼
ingestion worker          ── bootstrap.build_registry (control-plane connections + plugins)
  │                          workflow id: ingest.{tenant}.servicenow.kb_knowledge
  ▼
ConnectorCorpusSource     ── plugin.plan("sync_kb")
  │                          → ServiceNowConnector.execute() (connector.py:562)
  ▼
ServiceNowConnector.execute()  ── OAuth/Basic auth → GET /api/now/table/kb_knowledge
  │                                filter sys_updated_on>watermark, order asc (resumable)
  ▼
backfill / delta workflow ── parse HTML (text) → chunk → classify → DLP scan
  ▼
EnterpriseMemoryPort.upsert_chunks   (inmemory | cognee)
     keyed on doc_id = sys_id, ACL-scoped by kb_knowledge_base
```

## What the manifest declares

The ServiceNow manifest exposes the `kb_knowledge` corpus via an `IngestionSpec`
(`connector.py` `spec()`):

| Field | Value | Meaning |
|---|---|---|
| `corpus` | `kb_knowledge` | Corpus name (memory namespace). |
| `capability` | `sync_kb` | The resumable lane that drives the sync. |
| `cursor_field` | `sys_updated_on` | Monotonic delta key per article. |
| `doc_id_field` | `sys_id` | Upsert identity (replace-on-`doc_id`). |
| `body_field` | `text` | Article HTML body (inline in the Table-API row). |
| `body_mime` | `text/html` | Drives the HTML parser. |
| `acl_field` | `kb_knowledge_base` | Scopes visibility by the article's knowledge base. |
| `sensitivity_default` | `INTERNAL` | Default data class when unlabeled. |
| `citation` | `url=url`, `title=short_description`, `updated_at=sys_updated_on` | Citation metadata. |

Workflow id (deterministic, resume-safe): `ingest.{tenant}.servicenow.kb_knowledge`.

> Unlike S3, ServiceNow declares **no `fetch_capability`**: the article body
> (`text`) already rides inline in each Table-API row, so there is no per-document
> fetch step. That is also why the webhook → memory sink ingests `sync_kb`
> deliveries directly.

## Pipeline stages (`backfill_workflow` / `delta_workflow`)

```
ServiceNowConnector.sync_kb (paged, resumable)
   ─▶ parse HTML (text) ─▶ chunk ─▶ classify sensitivity ─▶ DLP scan
      ─▶ upsert surviving chunks by doc_id (=sys_id), ACL-scoped by kb_knowledge_base
```

- **Delta**: `sync_kb` filters `sys_updated_on>{watermark}`, orders ascending,
  and checkpoints the max `sys_updated_on` per page — so a resumed run never
  re-emits the boundary record.
- **Replace-on-`doc_id`**: re-ingesting an edited article replaces its chunks
  (keyed on `sys_id`).
- **ACL**: `kb_knowledge_base` scopes query-time visibility to the article's KB.

## Choosing the memory backend

Selected by env, not code (`memory_backend.py`):

```bash
CF_INGEST_MEMORY_BACKEND=inmemory   # default — hermetic, no external store
CF_INGEST_MEMORY_BACKEND=cognee     # Cognee knowledge graph
```

Locally this is chosen by `up.sh` via `CF_MEMORY_BACKEND` (`cognee` default;
`inmemory` for no external store). Cognee graph building runs on AWS Bedrock and
needs credentials in `deploy/local/.env`; without them documents still land but
`cognify` fails server-side by design.

## Running a KB backfill

Prerequisite: a `servicenow` connection registered in the control plane with a
valid Vault-backed credential (see [connection.md](./connection.md)), so the lane
can resolve live OAuth/Basic creds at execute time.

```bash
# list corpora that would be served (no Temporal needed)
python -m ingestion --list
#   → servicenow/kb_knowledge (capability=sync_kb) tenants=[dev]

# trigger one workflow
python -m ingestion --trigger \
  --connector servicenow --corpus kb_knowledge --tenant dev --mode backfill
```

`--mode` is `backfill` | `delta` | `auto`; the deterministic workflow id resumes
the same run across worker restarts.

### On-demand HTTP trigger

When the worker runs it serves an in-process trigger API (compose-internal,
default `0.0.0.0:8092`):

```bash
curl -s -X POST http://localhost:8092/v1/trigger \
  -H 'content-type: application/json' \
  -d '{"connector": "servicenow", "corpus": "kb_knowledge", "tenant": "dev", "mode": "delta"}'
```

### Automatic schedules

By default the worker reconciles a Temporal Schedule per corpus
(`CF_INGEST_SCHEDULE_ENABLED`, interval `CF_INGEST_SCHEDULE_INTERVAL_S`, default
15 min) and picks up connections created after boot without a restart — so once a
`servicenow` connection exists, `kb_knowledge` syncs on a cadence.

## Throughput knobs

`CF_INGEST_MAX_CONCURRENCY` (per-page fan-out) and `CF_INGEST_UPSERT_BATCH_SIZE`
(docs per embed/upsert flush) tune throughput only; the merge is deterministic.

## Related

- Webhook-triggered ingestion of the same records: [webhook.md](./webhook.md).
- Sink design and trade-offs: [`docs/connectors/sink_webhook.md`](../sink_webhook.md).
- Ingestion service overview: [`services/ingestion/README.md`](../../../services/ingestion/README.md).

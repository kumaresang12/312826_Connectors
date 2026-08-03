# S3 → Enterprise Memory ingestion

The ingestion lane syncs an S3 bucket/prefix into **Enterprise Memory** (a
vector / knowledge-graph store). It reuses the connector's `sync_objects`
capability for a resumable delta, fetches object bodies, then parses, chunks,
DLP-scans, classifies, and upserts them.

Service: `ingestion` (`services/ingestion/`). Unlike the MCP/REST paths, the
lane calls the connector plugin **directly** (no Kafka run) — the connector is
the `Source` at the ingestion boundary.

## Full path — S3 bucket into Enterprise Memory

```
trigger: python -m ingestion --trigger --connector aws-s3 --corpus objects --tenant <t>
  │        (or a Temporal Schedule, or POST /v1/trigger on :8092)
  ▼
ingestion worker          ── bootstrap.build_registry (control-plane connections + plugins)
  │                          workflow id: ingest.{tenant}.aws-s3.objects
  ▼
ConnectorCorpusSource     ── plugin.plan("sync_objects", include_body=true)
  │                          → S3Connector.execute() (connector.py:514)
  ▼
S3Connector.execute()     ── STS creds → _Boto3Backend.list_objects_v2 (paged, resumable)
  │                          _hydrate_body → get_object per object (connector.py:767)
  ▼
backfill / delta workflow ── parse (per MIME) → chunk → classify → DLP scan
  ▼
EnterpriseMemoryPort.upsert_chunks   (inmemory | cognee)   keyed on doc_id = key
```

## What the manifest declares

The S3 manifest exposes the `objects` corpus via an `IngestionSpec`
(`connector.py` `spec()`):

| Field | Value | Meaning |
|---|---|---|
| `corpus` | `objects` | Corpus name (memory namespace). |
| `capability` | `sync_objects` | The resumable lane that drives the sync. |
| `cursor_field` | `last_modified` | Monotonic delta key per object. |
| `doc_id_field` | `key` | Upsert identity (replace-on-`doc_id`). |
| `body_field` | `body` | Where the hydrated body lands on a record. |
| `body_mime` | `text/plain` | Fallback MIME when the object has none. |
| `mime_field` | `content_type` | Per-object content-type → parser selection. |
| `fetch_capability` | `get_object` | On-demand body fetch (used by metadata-only + webhook paths). |
| `sensitivity_default` | `INTERNAL` | Default data class when unlabeled. |
| `citation` | `url=key`, `title=key`, `updated_at=last_modified` | Citation metadata. |

Workflow id (deterministic, resume-safe): `ingest.{tenant}.aws-s3.objects`.

## Two ways bodies are fetched

`sync_objects` normally emits **metadata only** (cheap, no per-object GET). The
ingestion adapter turns it into full documents one of two ways:

1. **Inline hydration** — the adapter runs `sync_objects` with
   `include_body=true`, so `execute` fetches each object (`get_object` + decode)
   and stamps its `content_type` on the record (`_hydrate_body`).
2. **Deferred fetch** — a consumer that only received metadata (e.g. the
   [webhook sink](./webhook.md)) fetches each body itself through the declared
   `fetch_capability` (`get_object`). This keeps object bytes off the event
   transport, so object size never bounds ingestion.

Body handling by type (`_hydrate_body`):

| Object kind | Handling |
|---|---|
| Text (`text/*`, JSON/XML/YAML, or a known text extension) | UTF-8 decoded (`errors=replace`), content-type normalised. |
| Extractable binary (PDF, DOCX — by content-type or `.pdf`/`.docx` extension) | Raw bytes base64-shipped; pipeline extracts text. |
| Other binary (image, archive, …) | Body left empty; pipeline recognises the content-type and skips. |

## Pipeline stages (`backfill_workflow` / `delta_workflow`)

```
S3Connector.sync_objects (paged, hydrated)
   ─▶ parse (per MIME)  ─▶ chunk  ─▶ classify sensitivity  ─▶ DLP scan
      ─▶ upsert surviving chunks by doc_id (=key) into Enterprise Memory
```

- **Delta**: only objects with `last_modified` after the persisted watermark are
  emitted; the `{continuation_token, last_modified}` checkpoint is written per
  page, so a crashed run resumes mid-listing.
- **Replace-on-`doc_id`**: re-ingesting an edited object replaces its chunks
  (keyed on `key`) rather than accumulating stale ones.
- **DLP**: a REFUSE verdict drops that chunk; counts surface in the run outcome.

## Choosing the memory backend

Selected by env, not code (`memory_backend.py`):

```bash
CF_INGEST_MEMORY_BACKEND=inmemory   # default — hermetic, no external store
CF_INGEST_MEMORY_BACKEND=cognee     # Cognee knowledge graph
```

In the local stack this is chosen for you by `up.sh` via `CF_MEMORY_BACKEND`
(`cognee` default; `inmemory` for no external store):

```bash
./deploy/local/up.sh                                # cognee
CF_MEMORY_BACKEND=inmemory ./deploy/local/up.sh     # in-memory
```

Cognee graph building runs on AWS Bedrock and needs credentials in
`deploy/local/.env` — without them documents still land but `cognify` fails
server-side by design (`deploy/local/README.md`).

## Running an S3 backfill

The lane discovers connectors + active control-plane connections at boot
(`ingestion.bootstrap`), registers each declared corpus, and serves them on a
Temporal task queue. Prerequisites: an `aws-s3` connection registered in the
control plane (see [connection.md](./connection.md)) with a valid Vault-backed
credential, so the lane can resolve live creds at execute time.

### List what would be served (no Temporal needed)

```bash
python -m ingestion --list
```

Prints discovered plugins, fetched connections, and the corpora that would be
registered (e.g. `aws-s3/objects (capability=sync_objects) tenants=[dev]`).

### Trigger one workflow

```bash
python -m ingestion --trigger \
  --connector aws-s3 --corpus objects --tenant dev --mode backfill
```

`--mode` is `backfill` | `delta` | `auto`. The workflow id is deterministic, so
a re-trigger resumes the same run across worker restarts; add `--run-suffix` to
start a fresh one.

### On-demand HTTP trigger

When the worker runs, it also serves an in-process trigger API (compose-internal,
default `0.0.0.0:8092`, `CF_INGEST_HTTP_ENABLED`):

```bash
curl -s -X POST http://localhost:8092/v1/trigger \
  -H 'content-type: application/json' \
  -d '{"connector": "aws-s3", "corpus": "objects", "tenant": "dev", "mode": "delta"}'
```

### Automatic schedules

By default the worker reconciles a Temporal Schedule per corpus
(`CF_INGEST_SCHEDULE_ENABLED`, interval `CF_INGEST_SCHEDULE_INTERVAL_S`, default
15 min), and a background loop picks up connections created after boot without a
restart. So once an `aws-s3` connection exists, its `objects` corpus starts
syncing on a cadence with no manual trigger.

## Throughput knobs

| Var | Purpose |
|---|---|
| `CF_INGEST_MAX_CONCURRENCY` | Per-page prepare/upsert fan-out ceiling. |
| `CF_INGEST_UPSERT_BATCH_SIZE` | Documents per embed/upsert flush. |

Raising them changes only throughput, not the result (the merge is
deterministic).

## Related

- Webhook-triggered ingestion of the same records: [webhook.md](./webhook.md).
- Sink design and trade-offs: [`docs/connectors/sink_webhook.md`](../sink_webhook.md).
- Ingestion service overview: [`services/ingestion/README.md`](../../../services/ingestion/README.md).

# 3. Cognee (Enterprise Memory sink)

Cognee is the **terminal sink of the ingestion lane** — where governed documents
land and the knowledge graph is built for retrieval. It is one implementation of
the platform's `EnterpriseMemoryPort`; the backend is chosen **per-deployment**
via env, not in code.

Two components write to it, through the same port:

- `ingestion-worker` — the scheduled/durable lane (Temporal).
- `ingestion-webhook-sink` — the event-driven lane (signed webhook deliveries).

> Local wiring: [`deploy/local/memory/docker-compose.cognee.yaml`](../../deploy/local/memory/docker-compose.cognee.yaml).
> Backend selection: `services/ingestion/src/ingestion/memory_backend.py`.
> Adapter: `services/ingestion/src/ingestion/cognee_memory.py`.
> Background/trade-offs: [`../connectors/sink_webhook.md`](../connectors/sink_webhook.md).

---

## 3.1 How the sink is selected

`CF_INGEST_MEMORY_BACKEND` picks the builder in `memory_backend._BUILDERS`:

- `inmemory` (default) — hermetic, chunks stay in-process, nothing to configure.
- `cognee` — the Cognee adapter, configured by the `CF_INGEST_COGNEE_*` vars below.

An **unknown** value raises rather than silently degrading (a typo that quietly
falls back to a store nobody can query is expensive to debug).

Locally, `up.sh` layers `memory/docker-compose.cognee.yaml` when
`CF_MEMORY_BACKEND=cognee` (the default), which both runs a Cognee server and
sets `CF_INGEST_MEMORY_BACKEND=cognee` + the `CF_INGEST_COGNEE_*` vars on both
writers.

---

## 3.2 Client-side env (the writers → Cognee)

Set these on `ingestion-worker` **and** `ingestion-webhook-sink`:

| Variable | Default | Meaning |
|----------|---------|---------|
| `CF_INGEST_MEMORY_BACKEND` | `inmemory` | Set to `cognee` to use Cognee. |
| `CF_INGEST_COGNEE_URL` | `http://localhost:8000` (adapter default); `http://cognee:8000` locally | Base URL of the Cognee server. |
| `CF_INGEST_COGNEE_API_KEY` | — | If set, used instead of email/password. |
| `CF_INGEST_COGNEE_EMAIL` | `default_user@example.com` | Login when access control is on. |
| `CF_INGEST_COGNEE_PASSWORD` | `default_password` | Login password. |
| `CF_INGEST_COGNEE_COGNIFY` | `true` (lane); `0`/off for the webhook sink | Build the graph (`/cognify`) after storing (`/add`). |
| `CF_INGEST_COGNEE_TIMEOUT_S` | adapter default (~120s); `900` for the webhook sink | HTTP client patience; large docs take minutes to accept. |

Notes:
- **`cognify` is the only stage that needs an LLM.** With it off, documents are
  still stored (`/add`) and searchable by content; only graph extraction is
  deferred. The webhook path defaults it **off** because it fetches objects
  whole (a 29.5 MiB PDF → ~2,700 chunks is slow and bills real Bedrock tokens).
- **Tenant isolation** is handled by the adapter, which writes **one Cognee
  dataset per `(tenant, corpus)`** (`cognee_memory.dataset_name`) — the writer is
  the only client. You generally keep Cognee in single-user mode.

---

## 3.3 Server-side env (the Cognee server itself)

Only relevant if you run Cognee yourself (the local `cognee` service). Cognee's
graph building runs on **AWS Bedrock** (Claude for extraction, Titan for
embeddings). Key vars (full annotated list in the compose override):

| Variable | Purpose |
|----------|---------|
| `ENABLE_BACKEND_ACCESS_CONTROL` | `false` = single-user; `true` = per-user auth (writer logs in). |
| `VECTOR_DB_PROVIDER` / `GRAPH_DATABASE_PROVIDER` | Embedded `lancedb` / `kuzu` locally (no extra infra). |
| `LLM_PROVIDER=bedrock`, `LLM_MODEL`, `LLM_ARGS` | Bedrock LLM for `cognify` (model id carries **no** `bedrock/` prefix). |
| `LLM_INSTRUCTOR_MODE=tool_call` | Claude-on-Bedrock structured output route (json_schema_mode fails). |
| `EMBEDDING_PROVIDER=bedrock`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS` | Titan embeddings (model id **does** need the `bedrock/` prefix). |
| `AWS_ACCESS_KEY_ID/SECRET/SESSION_TOKEN`, `AWS_REGION` (+ `AWS_REGION_NAME`/`AWS_DEFAULT_REGION`) | Bedrock credentials/region. |
| `LLM_API_KEY` (`BEDROCK_API_KEY`) | Bedrock API key; wins over IAM creds. |
| `COGNEE_SKIP_CONNECTION_TEST` | Skip LLM/embedding preflight at boot. |

A **credential-free boot is valid**: `/add` still stores every document, and the
adapter logs the `cognify` failure instead of failing the ingest — so the
S3 → Cognee flow stays observable without AWS access.

---

## 3.4 Pointing at another Cognee

### Case A — a different Cognee server, same lane

You already ingest via Cognee and just want a different server (e.g. a shared
staging Cognee):

1. Point both writers at it:

   ```bash
   CF_INGEST_MEMORY_BACKEND=cognee
   CF_INGEST_COGNEE_URL=https://cognee.example.com
   # auth: either an API key…
   CF_INGEST_COGNEE_API_KEY=<key>
   # …or email/password (when ENABLE_BACKEND_ACCESS_CONTROL=true)
   CF_INGEST_COGNEE_EMAIL=<user>
   CF_INGEST_COGNEE_PASSWORD=<pass>
   CF_INGEST_COGNEE_TIMEOUT_S=900
   ```

2. Don't run the local `cognee` container — set `CF_MEMORY_BACKEND=inmemory` on
   `up.sh` (so it layers no local Cognee) but explicitly set
   `CF_INGEST_MEMORY_BACKEND=cognee` + `CF_INGEST_COGNEE_URL` on the writers, or
   simply omit the local `cognee` service in your own compose/k8s and set the
   client env. In Kubernetes, put these in the ConfigMap/Secret for
   `ingestion-worker` and `ingestion-webhook-sink`.

3. Restart the writers and verify (below).

### Case B — self-hosting the Cognee server in production

Run the Cognee image (`deploy/local/memory/cognee.Dockerfile`, which adds the
`cognee[aws]` extra) as its own Deployment/StatefulSet:

- Give it **persistent volumes** for the embedded stores
  (`/app/cognee/.data_storage`, `/app/cognee/.cognee_system`) — or configure an
  external vector/graph DB via `VECTOR_DB_PROVIDER` / `GRAPH_DATABASE_PROVIDER`.
- Provide **Bedrock credentials** (IRSA / a Secret) and the `LLM_*` / `EMBEDDING_*`
  env; keep `LLM_INSTRUCTOR_MODE=tool_call` and Titan embeddings with the
  `bedrock/` prefix.
- Expose it as a Service; point the writers' `CF_INGEST_COGNEE_URL` at it.
- Consider `COGNEE_SKIP_CONNECTION_TEST=false` once creds are in place so Bedrock
  reachability is verified at boot rather than on first `cognify`.

### Case C — a different memory backend entirely (not Cognee)

The sink is pluggable. To add, say, a managed vector store:

1. Implement `EnterpriseMemoryPort` in a new module under `ingestion`.
2. Register a builder in `ingestion.memory_backend._BUILDERS` keyed by a new
   `CF_INGEST_MEMORY_BACKEND` value.
3. (Local) add a sibling `deploy/local/memory/docker-compose.<name>.yaml` if it
   needs a server; `up.sh` layers it when `CF_MEMORY_BACKEND=<name>`.

No change to parsing, chunking, DLP, classification, citations, or the ingestion
workflow — only the terminal sink moves. See
[`../connectors/sink_webhook.md`](../connectors/sink_webhook.md).

---

## 3.5 Verify checklist

- [ ] `CF_INGEST_MEMORY_BACKEND=cognee` and `CF_INGEST_COGNEE_URL` set on **both**
      `ingestion-worker` and `ingestion-webhook-sink`.
- [ ] Auth configured (API key, or email/password matching the server).
- [ ] Server reachable: `curl -s -o /dev/null -w '%{http_code}' $CF_INGEST_COGNEE_URL/docs` → `200`.
- [ ] A backfill/webhook delivery results in documents in the target Cognee
      (query `…/docs` or the search API); with `COGNIFY=true`, the graph builds
      (needs Bedrock).
- [ ] Large-document deliveries don't time out (`CF_INGEST_COGNEE_TIMEOUT_S` high
      enough).

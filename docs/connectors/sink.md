# Sinks — catalog & how to build your own

**Status:** catalog / design reference
**Companion docs:** [`sink_webhook.md`](./sink_webhook.md) (the deep design of the
webhook-push vs memory-backend choice), [`../integration/cognee.md`](../integration/cognee.md)
(the Cognee memory sink), [`../deployment/connections.md`](../deployment/connections.md)
(how connections are built today).

A **sink** is any destination a connector's output flows into. This document
inventories the sinks the platform can connect to today, the ones we can build
next, and exactly how to write a **custom sink**. It is also the reference for
the planned **connection-builder wizard** (React Flow: *connector → sink*), where
each sink type becomes a node with a config schema.

---

## 1. What a sink is here

A capability run produces **records**. Today those records already reach three
destinations (see [`sink_webhook.md`](./sink_webhook.md) §1):

| Destination | What lands there | Durable? |
|-------------|------------------|----------|
| Control-plane run record (`runs` table) | status, counters, and the full `records` array | Yes (Postgres) |
| Tenant event topic `cf.events.{tenant}.{connector}` | an `EventEnvelope` whose payload embeds the records | Yes (Kafka) |
| `EnterpriseMemoryPort` (ingestion/corpus lane only) | parsed, chunked, DLP-classified documents | depends on the backend |

So "adding a sink" means one of: a new **Enterprise Memory backend**, a new
**consumer of the event stream**, or a new **outbound delivery target**. Those
are three different extension points, described next.

---

## 2. Sink taxonomy (the four kinds)

| Kind | Extension point | Data shape it receives | Governance (DLP/ACL/chunking) | Good for |
|------|-----------------|------------------------|-------------------------------|----------|
| **A. Memory / retrieval sink** | `EnterpriseMemoryPort` (implement + register a builder) | governed **chunks** (`DocumentUpsert`) | ✅ applied *before* the sink | vector DBs, graph DBs, search indices — anything you query for RAG |
| **B. Stream sink** | Kafka consumer of `cf.events.{tenant}.{connector}` | `EventEnvelope` with inline records | ❌ raw records | your own downstream services, ETL, analytics |
| **C. Outbound push sink** | a `northbound-webhooks` **subscription** | signed `EventEnvelope` over HTTPS | ❌ raw records | SaaS destinations, customer endpoints, serverless functions |
| **D. Webhook→memory bridge** | `ingestion-webhook-sink` (already exists) | a signed `EventEnvelope`, then re-ingested | ✅ re-runs the governed pipeline | event-triggered ingestion into a memory sink |

The important distinction: **only Kind A (and the Kind D bridge) run the
governed pipeline** — chunking, DLP refusal, classification, citations, ACL
enforcement — before writing. Kinds B and C hand over the raw records and make
the *consumer* responsible for governance. Picking the wrong kind means
reimplementing our governance stack outside the platform;
[`sink_webhook.md`](./sink_webhook.md) is the long-form argument for why.

---

## 3. Sinks available today

| Sink | Kind | Selector / mechanism | State |
|------|------|----------------------|-------|
| **In-memory** (`InMemoryEnterpriseMemory`) | A | `CF_INGEST_MEMORY_BACKEND=inmemory` (default) | ships — for tests / credential-free boot; not durable |
| **Cognee** (`CogneeEnterpriseMemory`) | A | `CF_INGEST_MEMORY_BACKEND=cognee` + `CF_INGEST_COGNEE_*` | ships — see [integration/cognee.md](../integration/cognee.md) |
| **Tenant event topic** `cf.events.{tenant}.{connector}` | B | subscribe a Kafka consumer | ships — `northbound-events` republishes every run outcome |
| **Outbound webhook subscription** | C | `northbound-webhooks` subscription (URL + HMAC secret) | ships — signed `EventEnvelope` delivery with retries + DLQ |
| **Webhook → memory receiver** (`ingestion-webhook-sink`) | D | `webhook-sink` profile; writes through the memory port | ships — see [sink_webhook.md](./sink_webhook.md) §7 |

`inmemory` and `cognee` are the only two `EnterpriseMemoryPort` implementations
registered today:

```91:94:services/ingestion/src/ingestion/memory_backend.py
_BUILDERS: dict[str, Callable[[], EnterpriseMemoryPort]] = {
    "inmemory": _build_inmemory,
    "cognee": _build_cognee,
}
```

---

## 4. Candidate sinks we can build

These are natural next sinks. The **Kind** column tells you which extension
point implements it (and therefore whether governance is automatic).

### 4.1 Memory / retrieval sinks (Kind A — implement `EnterpriseMemoryPort`)

| Sink | Notes |
|------|-------|
| **pgvector** (Postgres) | Zero new infra — the control plane already runs Postgres. Great default durable vector sink. |
| **Qdrant** / **Weaviate** / **Milvus** | Dedicated vector DBs; strong filtering, hybrid search. |
| **Pinecone** | Managed vector DB; simplest to operate, per-namespace isolation maps to `(tenant, corpus)`. |
| **Elasticsearch / OpenSearch** | Full-text + vector; good when keyword search matters as much as semantic. |
| **Neo4j / Neptune** | Graph sink (an alternative to Cognee's built-in graph) for entity/relationship retrieval. |
| **Redis (RediSearch)** | Low-latency vector cache tier. |

All of these receive governed `DocumentUpsert` chunks and must enforce ACLs on
`search` (§5). Per-tenant isolation maps cleanly to a namespace/index/collection
per `(tenant, corpus)`, exactly as the Cognee adapter does with datasets.

### 4.2 Stream / analytics sinks (Kind B — Kafka consumer or a small forwarder)

| Sink | Notes |
|------|-------|
| **Snowflake / BigQuery / Redshift** | Land records in a warehouse for analytics. |
| **S3 / GCS / Azure Blob (Parquet/JSONL)** | Data-lake landing zone; cheap, replayable. |
| **Delta Lake / Iceberg** | Lakehouse tables. |
| **Kinesis / Google Pub/Sub / Azure Event Hubs** | Bridge our Kafka topic to another cloud's bus. |

These consume `EventEnvelope`s off `cf.events.*`. The consumer owns schema,
batching, and governance.

### 4.3 Outbound push / SaaS sinks (Kind C — a webhook subscription)

| Sink | Notes |
|------|-------|
| **Generic HTTPS webhook** | Any endpoint that accepts a signed `EventEnvelope`. |
| **Slack / Teams** | Notify on run outcomes / new records (via a thin receiver that reshapes the envelope). |
| **ServiceNow / Jira / Salesforce** | Create/update records downstream — often via the connector's *own* write capability rather than a raw webhook. |
| **AWS Lambda / Cloud Functions (function URL)** | Serverless post-processing. |

These reuse the existing `northbound-webhooks` delivery plane (HMAC-SHA256
signing, timestamp tolerance, retries, dead-letter). No new code — just a
subscription.

---

## 5. Writing a custom sink (Kind A — the governed one)

This is the extension point most people mean by "add a sink": a durable store
that receives the **governed, chunked** output and answers retrieval queries.
Adding one is *a new module plus one line* — no change to the ingestion
workflow, the worker, or the base compose file.

### 5.1 The contract

Implement `EnterpriseMemoryPort` (a `runtime_checkable` `Protocol`, so you only
need matching methods — no base class):

```51:89:services/ingestion/src/ingestion/memory.py
@runtime_checkable
class EnterpriseMemoryPort(Protocol):
    """Vector-store contract."""

    async def upsert_chunks(
        self,
        *,
        tenant: str,
        corpus: str,
        doc_id: str,
        chunks: Iterable[IngestedChunk],
    ) -> None:
        """Replace every prior chunk for (tenant, corpus, doc_id) with *chunks*."""

    async def upsert_batch(self, documents: Sequence[DocumentUpsert]) -> None:
        """Replace many documents in one call (A-P4 batched throughput).

        Semantically equivalent to calling :meth:`upsert_chunks` once per
        document, but exposed as a single verb so a real backend can batch
        the embed + write. Implementations MAY parallelise internally; the
        caller already bounds how many batches are in flight at once.
        """

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        caller_principals: frozenset[str],
        limit: int = 10,
    ) -> list[IngestedChunk]:
        """Return chunks matching *query* that the caller may see.

        The port is responsible for ACL enforcement -- the retrieval
        side never sees a chunk it shouldn't. Ranking is
        implementation-defined; the in-memory fake uses substring
        containment so tests stay deterministic without an embedding
        model.
        """
```

Contract rules that matter:

- **Upsert = replace.** `upsert_chunks` / a `DocumentUpsert` **replaces** every
  prior chunk for `(tenant, corpus, doc_id)`. This is what makes re-runs
  idempotent and delta-correct.
- **Empty chunks means delete.** A `DocumentUpsert` with an empty `chunks` tuple
  evicts the document (e.g. when DLP refused every chunk). Honour it, or deleted
  documents linger.
- **You own ACL enforcement on read.** `search` must return only chunks the
  `caller_principals` may see — filter with `ingestion.acl.principals_intersect`.
  The retrieval side must never see a chunk it shouldn't.
- **Isolate by `(tenant, corpus)`.** Use a namespace/collection/index/dataset
  per pair, as the Cognee adapter does (`cognee_memory.dataset_name`).
- **`upsert_batch` may parallelise** internally; the caller already bounds
  in-flight batches.

The unit of `upsert_batch`:

```36:48:services/ingestion/src/ingestion/memory.py
@dataclass(frozen=True, slots=True)
class DocumentUpsert:
    """One document's worth of chunks to (idempotently) replace.

    The unit of :meth:`EnterpriseMemoryPort.upsert_batch`. An empty
    ``chunks`` tuple is meaningful — it evicts the document's prior
    chunks (delta correctness when every chunk was refused by DLP).
    """

    tenant: str
    corpus: str
    doc_id: str
    chunks: tuple[IngestedChunk, ...] = field(default_factory=tuple)
```

### 5.2 Steps

1. **Write the adapter.** New module, e.g.
   `services/ingestion/src/ingestion/pgvector_memory.py`, with a class
   `PgVectorEnterpriseMemory` implementing the three methods above. Embed on
   write, store `(tenant, corpus, doc_id, order, text, acl, metadata, vector)`,
   and filter by ACL on `search`.

2. **Register a builder.** Add one entry to `_BUILDERS` in
   `services/ingestion/src/ingestion/memory_backend.py`, keyed by the value
   operators will set in `CF_INGEST_MEMORY_BACKEND`, reading its own
   `CF_INGEST_<NAME>_*` env (URL, credentials, timeouts) exactly like
   `_build_cognee` does:

   ```python
   def _build_pgvector() -> EnterpriseMemoryPort:
       from ingestion.pgvector_memory import PgVectorEnterpriseMemory  # lazy import
       return PgVectorEnterpriseMemory(
           dsn=_env("CF_INGEST_PGVECTOR_DSN"),
           # embedding model, dimensions, timeouts, …
       )

   _BUILDERS = {
       "inmemory": _build_inmemory,
       "cognee": _build_cognee,
       "pgvector": _build_pgvector,   # <-- new
   }
   ```

   Keep the import **inside** the builder so the extra dependency only loads when
   the backend is selected (the `inmemory` default must stay dependency-free).

3. **(Local) add a compose override** if the sink needs a server:
   `deploy/local/memory/docker-compose.<name>.yaml` that runs the store and sets
   `CF_INGEST_MEMORY_BACKEND=<name>` + `CF_INGEST_<NAME>_*` on both
   `ingestion-worker` and `ingestion-webhook-sink`. `up.sh` layers it when
   `CF_MEMORY_BACKEND=<name>` — mirroring `memory/docker-compose.cognee.yaml`.

4. **Wire the writers in prod** by setting the same env on `ingestion-worker`
   and `ingestion-webhook-sink` (ConfigMap/Secret in k8s).

5. **Test against the fake first.** `InMemoryEnterpriseMemory` is the reference
   implementation and the test doubles subclass it (see
   `services/ingestion/tests/test_webhook_sink.py`). Assert upsert-replaces-prior,
   empty-chunks-deletes, and ACL filtering on `search`, then run the S3→sink flow
   locally.

> An unknown `CF_INGEST_MEMORY_BACKEND` **raises** rather than silently falling
> back to the in-memory fake — a typo that quietly degrades to a store nobody can
> query looks exactly like "the external service isn't receiving anything".

### 5.3 Custom stream / push sinks (Kinds B & C)

- **Kind B (stream):** write a Kafka consumer of `cf.events.{tenant}.{connector}`
  (or a small forwarder service). You own schema mapping and governance. Nothing
  in the platform needs to change.
- **Kind C (push):** create a `northbound-webhooks` subscription pointing at your
  endpoint with a shared HMAC secret. If the destination needs a different shape
  than `EventEnvelope`, put a thin receiver in front that verifies the signature
  and reshapes. See [`sink_webhook.md`](./sink_webhook.md) for the delivery
  contract.

---

## 6. A sink is a pipeline step (not a standing attachment)

The taxonomy above is the data model for a **pipeline** builder — the design in
[`connector-sink.md`](./connector-sink.md). The key principle: **a sink only
writes when a pipeline runs.** You wire `Trigger → Connector → Sink(s)` on a
canvas, and the sink step executes on demand (manual "Run now", a schedule, or an
inbound event) — not as an always-on backend.

- **Nodes.** A **trigger node**, a **source node** (a connector instance +
  capability), and one or more **sink nodes** (kinds from §2). Each sink type
  declares a **config schema** (fields + which are `secret` → `vault://` refs), so
  the canvas renders a form per node and validates before save.
- **Edges = pipeline steps.** An edge means "when this pipeline runs, route the
  governed output to this sink". One source can **fan out** to several sinks in a
  single run (e.g. `S3 → Cognee` *and* `S3 → webhook`).
- **On demand.** The sink write is the terminal step of a triggered run, resolved
  at run time. This retires the notion of a single process-global memory backend
  in favour of a per-pipeline sink selection.
- **Secrets.** Sink credentials use the same `vault://…#field` convention
  ([connections.md](../deployment/connections.md#2-how-vault-references-work)),
  written via `POST /v1/secrets/material`; the pipeline stores only refs.
- **What's needed:** a **sink registry** (id, kind, config schema, secret fields)
  plus a **pipeline** resource (trigger + source + sink steps, and `:run`). The
  governed sinks (Kind A/D) already have the runtime; the builder needs the
  metadata + a persistence surface + per-run sink resolution.

Full pipeline/trigger design and the phased plan: [`connector-sink.md`](./connector-sink.md).

---

## 7. Quick reference

| I want to… | Do this |
|------------|---------|
| Store governed chunks for RAG in a new store | Implement `EnterpriseMemoryPort`, register in `_BUILDERS`, set `CF_INGEST_MEMORY_BACKEND` (§5) |
| Push run outcomes to an external HTTPS endpoint | Create a `northbound-webhooks` subscription (Kind C) |
| Feed a warehouse / lake / another bus | Consume `cf.events.{tenant}.{connector}` (Kind B) |
| Trigger governed ingestion from an event | Use `ingestion-webhook-sink` (Kind D) |
| Use the built-in graph memory | `CF_INGEST_MEMORY_BACKEND=cognee` ([integration/cognee.md](../integration/cognee.md)) |

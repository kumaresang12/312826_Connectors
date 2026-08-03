# Sinks: webhook push vs a pluggable memory backend

**Status:** proposed
**Owner:** platform
**First consumer:** Cognee (external AI-memory / knowledge-graph service)
**Companion docs:**
`services/northbound-webhooks/README.md` (delivery plane),
`services/northbound-events/README.md` (the results bridge that feeds it),
`services/ingestion/README.md` (the corpus lane),
`docs/connectors/connector-landscape-map.md` (what each connector emits).

---

## 0. Why this document exists

An external pipeline wants to consume data that our connectors pull —
concretely, S3 objects landing in Cognee so it can build a knowledge
graph. There are exactly two shapes that work, they have genuinely
different ownership boundaries, and picking the wrong one means
reimplementing our governance stack outside the platform.

This document records both, grounded in code, so the choice is
deliberate. Everything below was verified against a running local
stack, not inferred from design intent.

---

## 1. Where connector output goes today

A capability run produces records. Those records reach three places:

| Sink | What lands there | Durable? |
|---|---|---|
| Control-plane run record (`runs` table) | Status, counters, **and the full `records` array** | Yes (Postgres) |
| Tenant event topic `cf.events.{tenant}.{connector}` | `EventEnvelope` whose payload embeds the same `records` | Yes (Kafka) |
| `EnterpriseMemoryPort` (corpus lane only) | Parsed, chunked, classified documents | **No — in-memory fake today** |

The second row is the one people miss. `northbound-events`' results
bridge republishes every runtime outcome onto the tenant topic, and the
payload carries the records inline rather than a pointer to them:

```109:124:services/northbound-events/src/northbound_events/results_bridge.py
    return EventEnvelope(
        tenant_id=outcome.tenant,
        connection_id=outcome.connection_id or UNKNOWN_CONNECTION,
        connector=outcome.connector,
        capability=outcome.capability,
        occurred_at=clock(),
        payload={
            "run_id": outcome.run_id,
            "status": outcome.status,
            "attempts": outcome.attempts,
            "records": outcome.records,
            "error_type": outcome.error_type,
            "error_message": outcome.error_message,
        },
        idempotency_key=f"run:{outcome.run_id}:{outcome.attempts}",
    )
```

So a subscriber receives data, not a notification. That is what makes
Option 1 viable at all.

---

## 2. Option 1 — webhook push

### 2.1 Shape

Register a standing subscription; `northbound-webhooks` HMAC-signs and
POSTs an envelope to the callback URL every time a matching run
completes.

```bash
curl -X POST http://localhost:8083/v1/webhooks/subscriptions \
  -H 'content-type: application/json' \
  -d '{"tenant_id":"acme-eu",
       "url":"https://cognee.internal/hooks/cf",
       "connector":"aws-s3",
       "capability":"sync_objects",
       "secret":"<>= 32 chars; returned once, never on read>"}'
```

### 2.2 Subscriptions are standing, not per-run

There is no per-run subscription. `tenant_id` is mandatory;
`connector` and `capability` are wildcards when omitted, so one
subscription can scope to a single capability, a whole connector, or
the entire tenant. Matching happens per envelope:

```60:74:services/northbound-webhooks/src/northbound_webhooks/models.py
    def matches(self, *, tenant_id: str, connector: str, capability: str) -> bool:
        """True iff an envelope with these coordinates should be delivered here.

        Filter precedence: tenant is mandatory, connector/capability
        are wildcards when ``None``.
        """
        if not self.active:
            return False
        if self.tenant_id != tenant_id:
            return False
        if self.connector is not None and self.connector != connector:
            return False
```

### 2.3 What it does not do

**It does not trigger runs.** The webhook is the delivery half only.
Nothing in the platform runs plain capabilities periodically — the
Temporal Schedules described in §3.2 exist for the corpus lane, not for
`:execute`. So the consumer (or a cron) still calls

```
POST /v1/connectors/{instance_id}:execute
```

and the results come back over the webhook. The consumer owns the
freshness loop.

### 2.4 Constraints the consumer must handle

- **Dedupe on `idempotency_key`**, not `run_id`. The retry
  orchestrator re-enqueues a failed run under its *original*
  `run_id`, so the key is `run:{run_id}:{attempts}`. Keying on
  `run_id` alone collapses the eventual success into the earlier
  failure and the consumer only ever hears that it broke.
- **Message size.** Envelopes traverse Kafka, which the broker allows up
  to 10 MB (`KAFKA_MESSAGE_MAX_BYTES`). A large `include_body` batch can
  still exceed it. Either bound `max_events` / `max_bytes`, or treat the
  webhook as a signal and pull records from `GET /v1/runs/{run_id}`.
  Note this ceiling only held below 10 MB once the event bus was aligned
  to the broker — see §7.5.
- **Raw records, not documents.** The consumer receives connector
  output verbatim. Parsing, chunking, dedupe, classification and
  citation are all its problem — unless it uses the receiver in §7,
  which hands them back to the platform.

### 2.5 Choose this when

The consumer already owns a pipeline and wants raw feedstock; you want
zero platform code; you need something running this week.

---

## 3. Option 2 — pluggable memory backend

### 3.1 Shape

The corpus lane already terminates at a protocol, not a concrete
store. Implement the protocol against the external service and the
whole lane redirects.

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
```

Three async verbs: `upsert_chunks` (replace one document's chunks),
`upsert_batch` (same semantics, many documents, so a real backend can
amortise embedding), and `search` (retrieve with ACL enforcement owned
by the port).

The swap point is one line — `InMemoryEnterpriseMemory()` is
constructed inline in the worker entrypoint:

```203:205:services/ingestion/src/ingestion/__main__.py
    registry, registrations, plugins, connections, resolver, base = (
        await _load_registry(InMemoryEnterpriseMemory())
    )
```

### 3.2 What you get that Option 1 does not give

This is the substance of the trade-off. Choosing the port means the
platform keeps ownership of:

| Capability | Where it lives |
|---|---|
| Periodic freshness | Temporal Schedule per `(tenant, connector, corpus)`, reconciled create-if-absent on worker boot, immediate backfill on creation |
| Cursor resume | `IngestionSpec.cursor_field` watermark, heartbeated per page so a crash resumes mid-backfill |
| Parsing + chunking | Per-object `content_type` selects the parser; binaries recognised and skipped |
| DLP refusal | Chunks refused before they reach the sink; counted in `chunks_refused` |
| Data classification | `data_class` per chunk, with `sensitivity_sources` provenance |
| ACL scoping | `AclScope` per chunk; the port enforces the intersection on read |
| Citations | `CitationSpec` → url / title / updated_at per document |
| Run reporting | Per-document status into the control-plane `runs` row |

Under Option 1, every row in that table is the consumer's
responsibility. The DLP and classification rows are the ones you
almost certainly do not want reimplemented outside the platform.

### 3.3 Configurability is a hard requirement

Today's target is Cognee. That must not become a hardcode — the
backend selection is env-driven so it can change without touching the
lane:

```
CF_INGEST_MEMORY_BACKEND=inmemory | cognee
```

`inmemory` stays the default so the hermetic test suites keep working
with no Postgres, no network and no LLM key — the same convention the
control plane uses for `CF_CONTROL_DATABASE_URL`. Adding a third
backend is a new module plus one branch in the factory.

### 3.4 Choose this when

The external service is meant to be a store the platform feeds, rather
than a pipeline that pulls from us. That is what the corpus lane was
built for.

---

## 4. Side by side

| | Option 1 — webhook | Option 2 — memory backend |
|---|---|---|
| Platform code | None | A backend module + factory |
| Who triggers | Consumer (cron / scheduler) | Temporal Schedule, automatic |
| Payload | Raw connector records | Parsed, chunked, governed documents |
| Governance (DLP, classification, ACL) | Consumer reimplements | Platform owns |
| Resume / delta | `sync_objects` watermark, consumer tracks runs | Built in, heartbeated |
| Size ceiling | 10 MB per envelope | None (direct upsert) |
| Failure handling | Webhook DLQ + replay | Temporal retry + activity heartbeat |
| Time to first data | Hours | Days |

They are not mutually exclusive. Option 1 is a reasonable way to prove
the data flow before committing to the port.

---

## 5. Impedance mismatches to resolve

Honest list of places where our model and an external memory service
do not line up. These are design decisions the backend module has to
make explicitly.

1. **Replace semantics.** `upsert_chunks` contractually *replaces*
   every prior chunk for `(tenant, corpus, doc_id)`. Append-only
   external APIs need a delete-then-add, which is not atomic. Delta
   re-ingestion correctness depends on getting this right, otherwise
   stale chunks accumulate for edited documents.
2. **Tenant isolation.** Our tenant is a first-class field. If the
   external service only has a flat namespace, tenancy must be encoded
   into it (e.g. a dataset per `{tenant}__{corpus}`), and that encoding
   becomes a security boundary — it needs a test.
3. **`search` fidelity.** The port returns `list[IngestedChunk]` with
   ACL filtering applied. A service that returns generated answers
   rather than chunks cannot round-trip that faithfully. Either
   reconstruct chunks from its response or leave `search` unimplemented
   and keep retrieval on the consumer's own surface.
4. **External LLM dependency.** Graph-building services typically
   require an LLM API key. That is a cost centre and a residency
   question — the platform's own lane has neither. It must not become a
   hard dependency of the default (`inmemory`) path.
5. **Empty-chunk eviction.** `DocumentUpsert` with an empty `chunks`
   tuple is meaningful: it evicts a document whose every chunk was
   refused by DLP. A backend that treats empty as a no-op silently
   leaks refused content that was previously indexed.

---

## 6. What shipped (Option 2, Cognee)

**Status:** landed and verified against Cognee `1.4.0` (`cognee/cognee:main`).

| File | Role |
|---|---|
| `services/ingestion/src/ingestion/cognee_memory.py` | `CogneeEnterpriseMemory` — the port over Cognee's HTTP API |
| `services/ingestion/src/ingestion/memory_backend.py` | `build_memory()`, the env-driven backend registry |
| `deploy/local/memory/docker-compose.cognee.yaml` | The Cognee service + the worker's redirect |
| `deploy/local/memory/select.sh` | `CF_MEMORY_BACKEND` → which override `up.sh`/`down.sh` layer |

### 6.1 Running it

```bash
./deploy/local/up.sh                                # cognee (default)
CF_MEMORY_BACKEND=inmemory ./deploy/local/up.sh      # no external store
```

Graph building additionally needs AWS Bedrock credentials in
`deploy/local/.env` (copy `.env.example`); §6.3 covers that path.
Compose auto-loads that file, so there is nothing to export.

The worker announces its choice on boot, which is the fastest way to
confirm the wiring:

```
ingestion: memory backend = cognee (http://cognee:8000, auth=login, cognify=True)
```

### 6.2 Verified end-to-end

Driven through Temporal against a live Cognee, not mocks:

1. Six documents ingested → one dataset `cf_dev__docs__3352bcf256a8`
   holding six data items.
2. The stored document opens with the provenance the platform resolved,
   so a citation survives the boundary:

```
Title: Demo document 3
Source: cf://demo/docs/demo-doc-000003
Connector: demo 0.0.0
Classification: internal
```

3. Re-running the same backfill left **six** items, not twelve —
   delete-then-add gives real replace semantics on an append-only API.
4. An empty chunk set evicted its document.
5. A second tenant with an identical `doc_id` landed in a separate
   dataset, untouched by the first.
6. With no LLM credentials, `add` returned 200 and `cognify` failed
   server-side — documents stored, graph absent, ingest unaffected.

Two Cognee behaviours worth knowing, since both are load-bearing and
neither is obvious from the API reference:

- A data item's `name` comes back **without** its extension (`extension`
  is a separate field), which is how the adapter re-finds a document to
  replace. It tolerates both shapes.
- `cognify` with `runInBackground: true` answers 200 before the graph is
  built, so a 200 is not evidence the graph exists. Check Cognee's own
  logs or `GET /api/v1/datasets/status`.

### 6.3 Graph building on AWS Bedrock

Cognee's LLM work runs on Bedrock rather than OpenAI: Claude Opus 4.7
(`us.anthropic.claude-opus-4-7`) for extraction, Titan Text Embeddings
V2 at 1024 dimensions for vectors. Both halves have to be set — cognee
falls back to OpenAI for whichever is left unset, so a Bedrock LLM alone
would still demand an OpenAI key.

Verified against a live Bedrock account: two documents upserted through
`CogneeEnterpriseMemory`, then a `GRAPH_COMPLETION` query answered from
the graph Claude built:

```
Q: Who led Aurora Payments' migration from Kafka to Pulsar, and what is their role?
A: ["Priya Raghunathan, Chief Technology Officer at Aurora Payments Ltd."]
```

Getting there needed two fixes that no amount of reading the
configuration reference would have predicted. Both are recorded at their
call sites, and both fail in ways that point away from the real cause:

1. **Supplying AWS credentials makes S3 support mandatory.**
   `tasks/ingestion/resolve_data_directories.py` imports `s3fs` whenever
   credentials are merely *present* — `is not None`, with no regard for
   `STORAGE_BACKEND` or whether any path is an `s3://` URL. The
   published image ships neither `s3fs` nor `boto3` (both live behind
   the `cognee[aws]` extra), so configuring Bedrock turns every
   `POST /api/v1/add` into `500 No module named 's3fs'` — an S3 error
   on an ingest that touches no S3. Hence `memory/cognee.Dockerfile`.
2. **Cognee's default structured-output mode is incompatible with
   Claude on Bedrock.** Its `BedrockAdapter` defaults to
   `json_schema_mode`, which LiteLLM renders as Bedrock's
   `outputConfig.format`; Claude rejects that field and every cognify
   dies in retries with `output_config.format: Extra inputs are not
   permitted`. `LLM_INSTRUCTOR_MODE=tool_call` declares the response
   model as a tool instead — Claude's native structured-output route.
   Measured across modes on this model: `json_schema_mode` and
   `bedrock_tools` fail; `tool_call`, `json_mode` and
   `markdown_json_mode` all succeed. `tool_call` is the default here
   because the schema is then enforced by the API rather than requested
   in a prompt.

The credential-free path is still deliberately valid, which is why the
Bedrock preflight is skipped by default: `add` stores documents without
any LLM, and the adapter treats a failed cognify as non-fatal. Set
`COGNEE_SKIP_CONNECTION_TEST=false` to have credentials checked at boot
instead of inside the first run.

One residual imprecision: token counting falls back to a TikToken
tokenizer, since no Bedrock-native tokenizer is wired up. Chunk-size
accounting is therefore approximate for Titan embeddings.

### 6.4 Not covered by that run

The S3 leg. This box has no AWS credentials and no `aws-s3` connection
was registered, so the source was the credential-free `demo/docs`
corpus. Everything downstream of the connector→`IngestedRecord` adapter
is identical — same workflow, chunker, DLP, classifier, upsert path — and
the adapter itself is covered by
`services/ingestion/tests/test_connector_source.py`. Registering an
`aws-s3` connection with live credentials is the one remaining step to
close the loop.

---

## 7. Option 1, made real: the webhook → memory receiver

§2 describes webhook push as "zero platform code, the consumer owns the
pipeline". That is true for a consumer that *has* a pipeline. It does not
work when the intended consumer is a memory service, and the gap is not
one of effort — it is that the two halves cannot speak:

- The delivery is a fixed `application/json` body (the serialised
  `EventEnvelope`, key-sorted) with `X-CF-Signature` / `X-CF-Timestamp`.
  There is no destination auth, no configurable headers, no body
  templating and no transform hook anywhere in `northbound-webhooks`.
- Cognee's ingest is `POST /api/v1/add` — multipart form-data with a
  `data` file part and a `datasetId`. It rejects the envelope outright.

So a subscription cannot name a memory service as its URL. Something has
to translate, and `ingestion.webhook_sink` is that something.

### 7.1 It reuses the lane rather than forwarding records

The obvious shim POSTs `payload.records` at Cognee and is done. That
throws away everything §3.2 lists: chunking, DLP refusal, classification,
citations, ACL scope, and replace-on-`doc_id`.

None of it has to be given up. The envelope carries the same raw records
the connector emitted, so the receiver wraps them in a one-page
`Source` and hands that to `backfill_workflow` — the *same* public entry
point the Temporal lane uses. Same mapping, same chunker, same DLP
profile, same classifier, same upsert. Only the trigger and transport
differ: an event instead of a schedule, HTTP instead of an in-process
call.

That mapping is shared code, not a copy:
`connector_source.record_from_raw` was lifted out of the adapter's private
`_to_record` so both callers use one implementation. Drift there would
mean the same S3 object producing different documents depending on which
path carried it.

What the receiver does *not* take over is delta cursors and run
reporting. A webhook delivery has no durable run of its own, so those
stay with the lane.

### 7.2 The event names the objects; the receiver reads them

An envelope cannot carry document bytes, and this is not a tuning problem.
A run's records reach a subscriber through Kafka, and the `:execute` path
refuses any buffered result over `CF_WORKER_MAX_RESULT_BYTES` (4 MiB)
specifically so a run cannot build a message the broker would reject. Three
things follow, all bad for documents:

- The cap is on the **whole batch**, so one large object also blocks the
  small ones listed beside it.
- PDFs and DOCX travel base64-encoded, inflating them by a third before
  they even reach the ceiling.
- Raising it does not help. Past the 4 MiB buffer sit a 10 MiB producer
  limit, a 10 MiB broker `message.max.bytes`, a 100 MB
  `socket.request.max.bytes`, and a JSON envelope that every hop holds in
  memory two or three times over.

The bucket behind `s3-karthik` settles the argument. `ingest/s3-userguide.pdf`
is **30,953,157 bytes** — 29.5 MiB, about 39 MiB once base64-encoded. That is
roughly ten times the batch cap and four times the broker's ceiling. No
configuration of the event plane ingests that document.

So bodies do not travel with the event. A connector declares how one
document's bytes can be read on demand:

```python
IngestionSpec(
    corpus="objects",
    capability="sync_objects",   # pages metadata
    doc_id_field="key",
    fetch_capability="get_object",  # reads one document
)
```

and `ingestion.hydrate` calls it **in process** — no broker, no HTTP envelope,
nothing that bounds size. It stays connector-agnostic by addressing the
capability through the spec's own field names, invoking it with
`{doc_id_field: <doc id>, "max_bytes": N}`; S3 keys `get_object` on `key` and
declares `doc_id_field="key"`, so the two line up with no per-connector code.
Reusing the connector rather than reading S3 here keeps credential brokering,
region handling and the AWS→SDK error taxonomy in the one place they are
already tested.

Both delivery shapes work, so the producing run's `include_body` stops
mattering:

| Delivered record | What happens |
| --- | --- |
| metadata only | body fetched from the source |
| body present | used as-is, no fetch |
| body present but `truncated` | re-fetched whole — a prefix parses "successfully" into a wrong document |

Pages are cut by **accumulated body bytes**, because a page boundary controls
two things that pull in opposite directions. The workflow upserts once per
page, and one upsert is one `cognify` — so a page per document would multiply
graph building, and its LLM bill, by the number of documents delivered. But a
single page for the whole delivery would hold every body at once, which is the
thing being avoided. A byte budget
(`CF_INGEST_SINK_PAGE_BYTES`, 8 MiB) gives both: ordinary documents ride
together in one upsert, while a document large enough to matter gets a page to
itself and is released before the next is fetched. A delivery naming twenty
large objects never holds twenty bodies.

What still bounds a single document is `CF_INGEST_BODY_MAX_BYTES` (64 MiB by
default, shared with the streaming lane), because text extraction needs the
whole file in memory — PDF and DOCX cannot be extracted from a stream. An
object above the cap is reported in `bodies_unavailable` rather than
truncated, and its neighbours still ingest. Since the receiver now reads the
source directly, it needs the same wiring the lane has: `CF_CONTROL_PLANE_URL`
plus `CF_INGEST_CONTROL_TOKEN` to resolve the event's `connection_id` to a
bucket and region, and `CF_INGEST_VAULT_ADDR` / `CF_INGEST_VAULT_TOKEN` to
resolve its `vault://` credentials. `CF_INGEST_SINK_HYDRATE=0` turns fetching
off and ingests strictly what a delivery carried.

**Graph building is opt-in here, unlike the lane.** This path fetches objects
whole, and whole objects are large: that one PDF extracts to ~2,700 chunks, and
`cognify` over that much text is slow and bills real Bedrock tokens. Documents
still land and are searchable by content — only the graph is deferred. Set
`CF_INGEST_SINK_COGNIFY=1` when it is worth the run. Relatedly, a large
document takes Cognee minutes to accept even with `cognify` off, and the 120 s
client default expires mid-write, which the receiver reports as a failed
delivery and the sender then retries — repeating the work. The receiver
therefore waits `CF_INGEST_SINK_COGNEE_TIMEOUT_S` (900 s); that is our
client's patience, not a Cognee setting.

**Either identifier names the connection.** `EventEnvelope.connection_id`
carries whatever the producing `RunResult` held, which on the results-bridge
path is the connection's *name* (`s3-karthik`), while the control plane keys
the same connection by UUID. The resolver accepts both, because matching only
one makes the receiver work from one trigger path and silently not from
another — a console-triggered run delivered `s3-karthik` and every body was
reported unavailable until this was fixed.

Two smaller decisions worth knowing. An object store serves anything uploaded
without an explicit type as `application/octet-stream`, which would classify a
perfectly extractable PDF as binary and skip it — so when the content-type is
uninformative the document id's extension gets a say. And a per-document
failure that retrying cannot fix (over the cap, deleted upstream, connector
not installed) is skipped and reported rather than failing the delivery, while
a transient one (throttling, a 5xx) still returns 503 so the sender retries.

### 7.3 Delivery contract

The sender retries non-2xx with backoff and dead-letters on exhaustion,
so status codes are the contract:

| Response | Meaning | Sender behaviour |
| --- | --- | --- |
| `401` | bad, stale or absent signature | retries, then DLQs — correct for a secret mismatch, which needs a human |
| `400` | body is not an `EventEnvelope` | retries, then DLQs |
| `200 ingested` | records became chunks in memory | done |
| `200 duplicate` | this event id was already processed | done |
| `200 ignored` | nothing to ingest: failed run, no records, or a capability with no ingestion corpus | done — retrying could not change the outcome |
| `503` | the memory backend failed | retries, so a brief Cognee outage does not lose the delivery |

Signature verification is a deliberate local copy of
`northbound_webhooks.signing`, which documents itself as the reference
implementation for subscribers to vendor. Importing the sender's module
into a receiver would couple two otherwise independent services.

Event ids are remembered only *after* a successful ingest, so a failure
leaves the id unseen and the retry is honoured instead of being swallowed
as a duplicate.

### 7.4 Running it

Opt-in, because it is useless without a subscription pointing at it and
it refuses to boot without a secret — an endpoint that ingests unsigned
bodies is an injection path straight into tenant memory.

```bash
# 1. a secret both halves share (>= 32 chars)
openssl rand -hex 32

# 2. put it in deploy/local/.env as CF_WEBHOOK_SINK_SECRET, then
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh

# 3. subscribe, using the SAME secret
curl -X POST http://localhost:8080/v1/subscriptions \
  -H "Authorization: Bearer $CF_INGEST_CONTROL_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"tenant_id":"acme-eu",
       "url":"http://ingestion-webhook-sink:8093/hooks/cf",
       "connector":"aws-s3","capability":"sync_objects",
       "secret":"<the same secret>"}'
```

| Variable | Default | Purpose |
| --- | --- | --- |
| `CF_INGEST_SINK_SECRET` | *(required)* | HMAC secret; must equal the subscription's |
| `CF_INGEST_SINK_CORPUS_SUFFIX` | `-webhook` | appended to the connector's corpus |
| `CF_INGEST_SINK_PATH` | `/hooks/cf` | receive path |
| `CF_INGEST_SINK_TOLERANCE_S` | `300` | replay window |
| `CF_INGEST_MEMORY_BACKEND` | `inmemory` | same sink selection as the lane |
| `CF_INGEST_SINK_HYDRATE` | `1` | fetch bodies the event did not carry |
| `CF_INGEST_BODY_MAX_BYTES` | `67108864` | per-document ceiling for that fetch |
| `CF_INGEST_SINK_PAGE_BYTES` | `8388608` | body bytes per upsert (and per `cognify`) |
| `CF_INGEST_SINK_COGNIFY` | `0` | build the graph for fetched objects |
| `CF_INGEST_SINK_COGNEE_TIMEOUT_S` | `900` | how long to wait for Cognee's write |

Fetching also needs what the lane has: `CF_CONTROL_PLANE_URL` and
`CF_INGEST_CONTROL_TOKEN` to resolve the connection, `CF_INGEST_VAULT_ADDR`
and `CF_INGEST_VAULT_TOKEN` to resolve its credentials. `up.sh` wires all of
these.

No host port is published; the sender reaches it as
`http://ingestion-webhook-sink:8093`, matching the ingestion-worker
invariant.

**Documents land in their own corpus.** `objects` for the lane,
`objects-webhook` for this path. That keeps the two distinguishable, and
stops them racing: `upsert_batch` replaces a document by delete-then-add,
which is not atomic, so two writers on the same `(tenant, corpus,
doc_id)` could interleave into a lost or duplicated document. Set the
suffix empty to converge them deliberately.

**A subscription cannot be scoped to one connection.** The filters are
`tenant_id` (required) plus optional `connector` and `capability` — there
is no `connection_id`. A subscription for `acme-eu` + `aws-s3` +
`sync_objects` therefore also fires for every other `aws-s3` connection
in that tenant.

### 7.5 Two platform bugs this surfaced

Both were latent, both are fixed, and neither is specific to the
receiver — a plain webhook consumer would have hit them identically.

**The event bus was capped below the broker.** `runtime-worker` raises
its Kafka producer/consumer ceilings to 10 MiB and the broker matches,
precisely so a large `RunResult` flows instead of poisoning the worker.
But `northbound_events.bus` (which republishes those results onto
`cf.events.*`, and which `northbound-webhooks` consumes through) was
still on aiokafka's 1 MiB default. So the bus happily consumed a payload
the runtime was configured to allow and then could not forward it, and
because a failed publish never commits the offset, the record was
redelivered forever — the consumer group wedged in a rebalance loop
rather than failing visibly. One `sync_objects` run with bodies hydrated
(1.4 MB from three ordinary documents) was enough:

```
MessageSizeTooLargeError: The message is 1422550 bytes when serialized
which is larger than the maximum request size you have configured
```

`MAX_MESSAGE_BYTES` now aligns `northbound_events.bus`, the results
bridge's own consumer, and `cf_bus.aiokafka_backend` with the runtime and
the broker.

**Bedrock silently ignored the output-token budget.** `cognify`
succeeded on small documents and failed on an ordinary ~17 KB AWS billing
document with:

```
InstructorRetryException: The output is incomplete due to a max_tokens
length limit
```

Graph extraction asks the model to return every entity and edge in a
chunk as one structured tool call, so the budget scales with how dense
the text is, not how long it is — and exhausting it does not degrade
gracefully: the JSON is cut mid-object, every instructor retry truncates
identically, and the document ends up stored but absent from the graph,
findable by neither chunk nor graph search.

Raising `LLM_MAX_COMPLETION_TOKENS` changed nothing, because cognee's
`BedrockAdapter` assigns `max_completion_tokens` to an attribute and
never copies it into the request it builds. The value that reaches the
model has to go through `LLM_ARGS`, which the adapter merges into the
LiteLLM call verbatim. Both are now driven from one knob
(`BEDROCK_LLM_MAX_TOKENS`, default 32768) so they cannot drift.

### 7.6 Verified end-to-end

Against the real `s3-karthik` connection (tenant `acme-eu`, bucket
`accenture-bucket-252627-927382858966`, `eu-west-2`):

1. `POST …:execute` with `sync_objects` + `include_body` → run succeeded.
2. Results bridged to `cf.events.acme-eu.aws-s3`, delivered signed to the
   receiver, HMAC verified.
3. Two documents chunked and upserted, one skipped:

```
ingest doc doc_id=ingest/S3 Billing.docx type=…wordprocessingml.document chunks=2 status=chunked
ingest doc doc_id=ingest/test.txt        type=text/plain                 chunks=1 status=chunked
ingest doc doc_id=ingest/s3-userguide.pdf                                chunks=0 status=skipped
ingested event=058ed6d1 tenant=acme-eu corpus=objects-webhook docs=2 chunks=3 refused=0
```

4. Cognee holds them in `cf_acme_eu__objects_webhook__8ecbf4e306cc`,
   separate from the lane's `cf_acme_eu__objects__a9f60130a34e`.
5. `cognify` on Bedrock Claude Opus 4.7 succeeded, and
   `GRAPH_COMPLETION` answered from the graph:

   > The S3 billing document describes the following charges: **Storage**
   > — based on object size, duration and storage class …
   > **Requests** — charges for GET, lifecycle and other requests …

The stored chunk text confirms the governance survived the trip — the
metadata a raw forward would have dropped:

```
Title: ingest/S3 Billing.docx  Source: ingest/S3 Billing.docx
Connector: aws-s3 0.1.0  Classification: internal
Updated: 2026-07-20T06:22:05+00:00
```

**Then the 29.5 MiB PDF, from a metadata-only event.** A second run with
`input: {}` — no `include_body`, exactly what the console sends — delivered
three object *names* and nothing else. The receiver fetched all three bodies
itself:

```
ingested event=e8b92287 tenant=acme-eu corpus=objects-webhook
  docs=3 fetched=3 unavailable=0 chunks=2682 refused=0
```

Cognee stores 7,145,301 bytes of extracted text for the PDF alone, with the
governance header intact:

```
Title: ingest/s3-userguide.pdf  Source: ingest/s3-userguide.pdf
Connector: aws-s3 0.1.0  Classification: internal
Updated: 2026-07-20T06:22:04+00:00

User Guide A…
```

An object roughly ten times the event plane's batch cap therefore ingests
end-to-end, from an envelope that carried no bytes at all. The delivery took
about four minutes, nearly all of it PDF extraction and Cognee's write.

Two things to know when reproducing it:

- **`sync_objects` is incremental.** It emits only objects with
  `LastModified` after a watermark and checkpoints per page, so the first run
  delivers the bucket and later runs deliver nothing until something changes.
  The receiver reports those as
  `200 ignored / envelope carries no records`. Use `list_objects`, or touch an
  object, to see traffic again. Note the watermark is held by
  `InMemoryCheckpointHandle` in the local stack — `SQLCheckpointHandle` exists
  but nothing constructs it — so restarting `runtime-worker` is what resets it,
  and the control plane's `/checkpoints` reads a table nobody writes.
- **`max_bytes` must fit a whole binary.** A truncated PDF is corrupt and text
  extraction fails, so the pipeline reports the object as unavailable rather
  than storing garbage. That is why `CF_INGEST_BODY_MAX_BYTES` defaults to
  64 MiB rather than something smaller.

### 7.7 Choose this over Option 2 when

Rarely, and knowingly. It is the right shape when the trigger must be an
*event* — something outside the platform decides when a corpus refreshes
and you do not want a schedule — or when a consumer that already receives
these webhooks wants the platform to also file the records into memory.

For "get S3 objects into Cognee", Option 2 remains the better route: no
size ceiling, no second copy of the delivery contract, delta cursors and
run reporting included, and one less service to keep alive.

---

## 8. Non-goals

- Replacing the webhook plane. Both sinks coexist; they serve
  different consumers.
- Making the external service the default. `inmemory` remains the
  default so CI stays hermetic.
- Retrieval routing. Whether agents query the external service
  directly or through our `search` verb is a separate decision.
- Embedding-model selection or residency policy for the external
  service. Out of scope here.

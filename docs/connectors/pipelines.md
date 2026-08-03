# Pipelines — the trigger-driven push plane

**Status:** P0–P7 built — the phased plan in [§8](#8-phased-build-plan) is complete
**Companion docs:**
[`sink.md`](./sink.md) (sink taxonomy),
[`connector-sink.md`](./connector-sink.md) (the React-Flow builder + in-page test clients),
[`../deployment/connections.md`](../deployment/connections.md) (connections today),
[`../architecture/delivery-semantics.md`](../architecture/delivery-semantics.md),
[`../architecture/mcp-tool-plane.md`](../architecture/mcp-tool-plane.md).

This doc defines a second first-class surface alongside **Connectors / Connections**:
a **Pipeline** — a trigger-driven flow that pushes a connector's governed output to
one or more **sinks**. It captures *why* the split exists, the *object model*, and
*how it composes the services we already run* so we build on top rather than rebuild.

---

## 1. Thesis: two planes over one run primitive

Everything the platform does reduces to one primitive: a **run** =
`connector.execute()` producing records (`cf.runs.*` → `runtime-worker` →
`cf.results.*`). The only questions are **what triggers a run** and **who consumes
its output**. Those two questions split cleanly into two planes:

| | **Tool plane (pull)** — exists today | **Pipeline plane (push)** — this doc |
|---|---|---|
| Initiated by | a caller asking *now* | a **trigger**: manual · schedule · event |
| Front door | **MCP** (`servicenow__list_incidents`) + **REST** (`:execute`) | a **Pipeline** definition + `:run` |
| Output goes to | back to the caller (records in the response) | fanned out to **sink(s)** (push) |
| Shape | request → response | trigger → source → [transform] → sink(s) |
| Consumer | agent / script | memory store · webhook · another system |
| Governance | per call | per **step** (DLP · classify · approve run as steps) |

Both planes share the same connector instances, Vault secrets, scheduler, bus, and
runtime-worker. **A pipeline is a composition/orchestration layer, not a second
execution engine.**

> ### Terminology note (important)
> The codebase already uses **northbound** = *consumer-facing*
> (`northbound-mcp`, `northbound-rest`, `northbound-webhooks`, `northbound-events`)
> and **southbound** = *vendor-system-facing* (`southbound-events`, where vendor
> events arrive). To avoid colliding with that convention we name the new surface
> the **Pipeline plane** (function), not "southbound". "Pull vs push" describes the
> output direction; it does not re-map the north/south service names.

---

## 2. Object model — mirror Connectors / Connections

```
Connector (type)  ─▶  Connection (configured, credentialed instance)  ─▶  Run          (one execution)
Pipeline  (configured flow, references Connections)                    ─▶  PipelineRun  (one execution)
```

- A **Connection** is a *noun*: a credentialed endpoint (package + version + config
  + `vault://` secret refs). Already exists (`POST /v1/connectors`).
- A **Pipeline** is a *recipe*: it **references** connections and wires
  `trigger → source → steps → sinks`. It is configured and runnable, exactly like a
  connection is — so the console gets `/pipelines` + a "Create pipeline" wizard,
  parallel to `/connections` + "New connection".
- A **PipelineRun** is one execution (mirrors a connector `Run`), reusing the
  existing runs store and observability.

```jsonc
// Pipeline (the saved artifact)
{
  "id": "sn-incidents-to-graph-and-slack",
  "tenant_id": "acme-eu",
  "name": "ServiceNow incidents → memory + Slack",
  "trigger":  { "type": "event",                       // manual | schedule | event
                "event": { "connector": "servicenow", "capability": "ingest_events" } },
  "source":   { "connection_id": "itsm-prod",          // an existing Connection
                "capability": "ingest_events",
                "input": {} },
  "steps":    [ { "type": "classify" },                // governed, ordered, runs
                { "type": "dlp", "profile": "strict" } ], // before every sink (§4.3)
  "sinks":    [ { "sink_type": "cognee",
                  "config": { "corpus": "acme-eu/itsm" } },
                { "sink_type": "connection.write",   // every sink's settings live
                  "config": {                        // under `config` (§4.2)
                    "connection_id": "slack-ops", "capability": "post_message",
                    "map": { "channel": "#incidents", "text": "{{short_description}}" },
                    "max_writes": 25, "require_approval": true } } ]
}
```

```jsonc
// PipelineRun (one execution)
{ "pipeline_id": "…", "run_ids": ["…"], "status": "succeeded",
  "steps_applied": [ { "type": "classify", "records_in": 12, "records_out": 12,
                       "classified": { "pii": 3, "internal": 9 } },
                     { "type": "dlp", "records_in": 12, "records_out": 11,
                       "refused": 1, "redacted": 3 } ],   // what governance did
  "sink_delivery": [ { "sink_type": "cognee", "status": "ok", "count": 11 },
                     { "sink_type": "connection.write", "status": "ok", "count": 3,
                       "run_ids": ["…", "…", "…"],          // one run per record
                       "approval_request_id": "oecon6Ja…" } ], // who allowed it
  "dlq": [] }
```

See [`connector-sink.md` §2–3](./connector-sink.md) for the canvas-node/API shape;
this doc is the plane-level model those build on.

---

## 3. Anatomy of a pipeline

### 3.1 Trigger (what fires the run)
| Type | Backed by | Fires when |
|---|---|---|
| **manual** ✅ | `POST /v1/pipelines/{id}:run` | an operator/agent clicks "Run" or calls the API |
| **schedule** ✅ | `PipelineScheduleTrigger` loop in `control-plane-api` | a cron/interval elapses |
| **event** ✅ | `PipelineEventTrigger` consuming `cf.events.*` by pattern | a matching envelope arrives |

All three land in one function — `pipeline_runner.start_pipeline_run` — so what
differs between a manual, scheduled and event-driven run is *when* it fires and
*where its records come from*, never how it is recorded. Every pipeline run gets
exactly one source `Run`, which is what keeps the console's Runs page, the
`pipeline_run_id` back-link and the §4.1 fan-out identical across triggers.

#### Schedule expressions

Two forms, both UTC, interpreted in exactly one place
(`control_plane_api.pipeline_schedule`):

| Form | Examples | Semantics |
|---|---|---|
| interval | `30s`, `15m`, `2h`, `1d`, `@every 15m` | measured **from the last firing**, so it means spacing, not a fixed grid |
| cron | `*/5 * * * *`, `0 6 * * 1-5`, `@hourly`, `@daily`, `@weekly`, `@monthly` | keeps its **absolute grid**, which is the reason to ask for cron |

Deliberate choices:

- **UTC only.** A schedule that silently followed the server's local zone would
  shift under a DST change or a container moving region, and a pipeline that
  quietly runs an hour late is worse than one that refuses to be created.
- **Validated at write time.** An unparseable schedule is a 400 from
  `POST /v1/pipelines`, not a pipeline that looks `active` and never fires.
- **10s floor on intervals.** A run dispatches a connector run *and* fans out to
  sinks, so faster firing would queue work faster than it can drain. Wanting
  "continuously" means wanting an event trigger.
- **Creating never fires.** The first due-time is one interval out, because
  saving a pipeline should not run it against production as a side effect —
  that is what `:run` is for.

#### How a due pipeline is found, and fired exactly once

The computed due-time is denormalised onto the pipeline as an indexed
`next_run_at` column rather than left inside the `trigger` JSON. Two reasons,
both load-bearing: "which pipelines are due?" becomes an indexed range scan
instead of a JSON predicate whose syntax differs between SQLite and Postgres;
and because only schedule triggers ever carry a value, `next_run_at IS NOT NULL`
*is* the "is this schedule-driven?" filter, so the loop never reads the JSON.

Firing is a **claim**, not a read — `Repository.claim_due_pipelines` advances
`next_run_at` past `now` in the same breath as selecting the row, via a
compare-and-set `UPDATE` guarded on the value just read. Only the caller whose
update reports one affected row proceeds. So two control-plane replicas ticking
at the same instant cannot both fire one pipeline: the loser simply sees no
work. The atomicity has to come from the database, which is why the claim lives
in the store rather than the loop. A pipeline whose schedule has become
unparseable is *disowned* (`next_run_at = NULL`) instead of retried forever.

Note the scope: this makes *firing* exactly-once and durable, not the run that
follows it. What happens when a run is interrupted after dispatch is §4.6.

#### Event matching

The matcher mirrors `northbound_webhooks.Subscription.matches`: tenant must
match, and an absent field is a wildcard — so `{}` means "any event for my
tenant", `{"connector": "servicenow"}` narrows to one system. Two envelope
shapes reach `cf.events.*` and **both** are legitimate sources:

- an **inbound vendor event** from `southbound-events`, whose `payload` *is* the
  record (a ServiceNow row, say), with no wrapper; and
- a **run outcome** republished by `northbound-events`' results bridge, which
  nests a list under `payload["records"]`.

Treating the first as "no records" would silently drop exactly the
system-to-system case event triggers exist for. Note the consequence of the
second: an event pipeline matching a connector will also see *run-outcome*
envelopes for that connector, not only vendor events — which is useful for
chaining, but means a broad matcher (`{}`) is broader than it first looks.

For an event trigger the event *is* the source, so there is nothing to dispatch
and nothing to wait for: the source run is born `succeeded` carrying the
envelope's records, and the fan-out runs inline. Synthesising the run rather
than special-casing the sink path means an event-driven pipeline is observable
exactly like a scheduled one, and P2 needed no changes to support it. An event
carrying no records is still a real run — the fan-out records `skipped` per
sink, which is the honest outcome and keeps a no-op event visible instead of
silently dropped.

#### Why not the existing machinery

`services/scheduler` reads like the obvious home for the schedule trigger, but
it is a **rate-limited dispatch gateway** (token bucket → `cf.runs.*`), not a
cron engine — it has no notion of time-based firing, so there was nothing to
hook into. Temporal Schedules do fire on time, but only interval-based and only
in the ingestion worker; adopting them here would put a Temporal client
dependency in the control plane to buy durability the claim already provides.
Both triggers therefore live in `control-plane-api`, where the pipeline store
is: a sidecar would need an API just to ask "what is due?" and "which pipelines
match this event?".

The event consumer subscribes by **regex pattern** (`^cf\.events\..+`), copying
`northbound-webhooks` rather than the control plane's own `RunResultsConsumer` —
the latter subscribes to an explicit topic list built from a configured
connector list, which cannot see a topic for a tenant that did not exist at
boot. Event topics are per tenant (`cf.events.{tenant}.{connector}`), so pattern
subscription is the only option that picks up a new tenant without a restart.

### 3.2 Source (where records come from)
A **connection + capability** run (e.g. `aws-s3.sync_objects`,
`servicenow.list_incidents`) **or** an inbound event envelope (for `event` triggers,
the event *is* the source records).

### 3.3 Steps (governed transform) — built (P5)

Two step types run today, in declared order, over the records the source
produced and **before any sink sees them** (§4.3):

| Step | Config | What it does |
|---|---|---|
| `dlp` | `profile` (`strict` · `permissive` · `shadow`), optional `fields` | scans every text leaf; `REDACT` rewrites the field, `REFUSE` **drops the whole record** |
| `classify` | `default`, `label_field`, `acl_field`, `acl_map` | assigns a `DataClass` per record, carried beside the records (never written into them) |

This is where the `classification` / DLP gaps called out in the
[master records](../master-records/README.md) get solved **generically** —
governance is a pipeline step, not per-connector code. Before P5 only the
memory sinks were governed at all; a `connection.write` or `outbound-webhook`
sink forwarded whatever PII the source held straight into another system.

**Why not `chunk · cite · ACL` too.** Those five stages are not peers. Chunking,
citations and ACL scope are properties of a *parsed document* — they need a
body, a MIME type and a tokenizer, which is why they live in the ingestion
service and operate on an `IngestedRecord`. A pipeline step operates on a raw
connector record dict (`{"number": "INC001", …}`), where "chunk this" has no
meaning. DLP and classification are the two that apply to a bare record, and
they were also the two missing everywhere except the memory lane.

### 3.4 Sinks (where output goes) — including the unlock
Sinks are the four kinds from [`sink.md` §2](./sink.md) **plus** the important new one:

| Sink | Kind | Governed? | Effect |
|---|---|---|---|
| `cognee` / memory backends | A memory | ✅ | write governed chunks to a retrieval store |
| `webhook-memory` bridge | D bridge | ✅ | event → governed ingest into memory |
| `outbound-webhook` | C push | raw | signed `EventEnvelope` to an HTTPS endpoint |
| `event-topic` | B stream | raw | republish to `cf.events.*` for consumers |
| **`connection.write`** | *new* — ✅ built (P4, §4.2) | policy + optional human approval | **run another connection's write/action capability** (e.g. `servicenow.create_incident`, `slack.post_message`) |

**`connection.write` is the unlock**: it makes pipelines *bi-directional* and
*system-to-system* — inbound event → act on a different system. This is what turns
the platform from "read + ingest" into a true Pinkfish-style integration fabric,
and it directly consumes the Write/Action lanes we're adding to connectors (see
[`01_itsm_servicenow…` §Write & Action](../master-records/01_itsm_servicenow_itsm_cmdb_change_kb.md)).

---

## 4. Execution model — compose, don't rebuild

A pipeline orchestrates existing pieces. The net-new runtime is a thin
**orchestrator** that, per trigger, resolves `source → steps → sinks[]` and drives
existing runs/deliveries:

| Pipeline concept | Reuses (already in repo) |
|---|---|
| trigger: manual | `POST /v1/connectors/{id}:execute` pattern |
| trigger: schedule | net-new loop + an indexed `next_run_at` claim (no cron engine existed) |
| trigger: event | `services/southbound-events` → `cf.events.*`, consumed with `northbound-events`' bus + pattern subscription |
| source run | `cf.runs.*` → `services/runtime-worker` → `cf.results.*` (unchanged) |
| step: DLP / classify | `libs/cf-dlp`'s `scan_payload` + `libs/cf-parse`'s `classify`, called **in-process** — the same functions `services/ingestion` runs (§4.3) |
| sink: memory | `EnterpriseMemoryPort` + ingestion pipeline (governed) |
| sink: outbound-webhook | `services/northbound-webhooks` (HMAC + retry + DLQ) |
| sink: event-topic | `services/northbound-events` republish |
| sink: `connection.write` | one `northbound-rest` action call per record, plus `services/approvals` for the gate |
| PipelineRun store / observability | the existing runs store + telemetry |

**Delivery semantics** ([`../architecture/delivery-semantics.md`](../architecture/delivery-semantics.md)):
retries/DLQ come free for webhook sinks (northbound-webhooks) and checkpointing for
source runs (runtime-worker). Per-**step** retry (a failing push shouldn't force a
full re-ingest) is the main new semantic to define.

### 4.1 Fan-out, as built (P2)

The fan-out hangs off **run completion**, not a poll: a run finishing is
precisely the moment its records exist. `:run` therefore returns while the
deliveries are still `pending`, and the push happens when the result arrives.

```
manual  POST /v1/pipelines/{id}:run   ┐
schedule next_run_at came due, claimed├─▶ pipeline_runner.start_pipeline_run
event   cf.events.* envelope matched  ┘        │
  │  creates PipelineRun, then the source RunRecord carrying
  │  pipeline_run_id (the back-link)                        ── returns 200 here
  │
  │  event trigger? the envelope IS the records, so the run is born
  │  `succeeded` and the fan-out below runs inline — skip to fan_out()
  ▼
northbound-rest → cf.runs.* → runtime-worker → cf.results.*
  ▼
run_results_consumer.apply_result()      ── run → succeeded + records
  │                          (or PATCH /v1/runs/{id}, the other lane —
  │                           both call one shared hook, apply_fan_out)
  │  run.pipeline_run_id set?  ──no──▶ done (an ordinary :execute run)
  ▼ yes
pipeline_sinks.fan_out()
  │
  │  pipeline_steps.apply_steps()        ── once, before the sink loop (P5)
  │      classify ──▶ a DataClass per record, carried beside them
  │      dlp      ──▶ REDACT rewrites a field · REFUSE drops the record
  │      StepError? ──▶ every sink failed, nothing delivered (fail closed)
  ▼
  │  per sink, isolated:
  │      resolve sink_type ──▶ no runtime? ──▶ skipped (a `planned` type)
  │      deliver ──▶ raised? ──▶ failed  (+ recorded in the run's dlq)
  ▼
PipelineRun ← sink_delivery[{sink, status, count, error}] + roll-up status
            ← steps_applied[{type, records_in, records_out, refused, …}]
```

Four deliberate choices:

- **Both completion lanes fan out.** A run can finish through the Kafka
  results consumer *or* through `PATCH /v1/runs/{id}`, which is how planes that
  own their orchestration (the ingestion worker on Temporal) finalize. Both call
  one `apply_fan_out`, so a pipeline's deliveries cannot be stranded `pending`
  because of which lane happened to complete its source. The hook is idempotent
  on the pipeline run's `finished_at` — whichever lane arrives first owns the
  delivery, and a run seen by both is not written twice.
- **Sinks are independent.** One failing sink cannot stop its siblings, so a
  flaky webhook never costs the tenant its memory write. The run rolls up to
  `failed` if any sink failed, while *keeping* the successful deliveries
  recorded — "memory landed, Slack didn't" is the useful thing to know.
- **A skip is not a failure.** A `planned` registry type with no runtime yet,
  or a run that produced no records, reports `skipped` with a reason. Retrying
  would never change the outcome (the same call the ingestion receiver makes
  with its `200 ignored`).
- **The engine is transport-free.** `pipeline_sinks.py` owns resolution,
  isolation, and roll-up; `pipeline_deliverers.py` owns each wire protocol. So
  the interesting behaviour is testable without a broker or a memory backend.

**The memory sink (`cognee` / `inmemory` / `webhook-memory`).** The governed
transform lives in the ingestion service and must stay there — re-implementing
any of it in the control plane would mean a pipeline's write was governed
differently from the lane's. So the control plane delivers a signed
`EventEnvelope` to `ingestion-webhook-sink`, which runs the *identical*
pipeline the Temporal lane runs, including fetching bodies the envelope did not
carry. Wired with `CF_CONTROL_MEMORY_SINK_URL` + `CF_CONTROL_MEMORY_SINK_SECRET`
(the latter must equal the receiver's `CF_INGEST_SINK_SECRET`); leave either
unset and fan-out stays off.

What P2 changes is *where* it lands. That lane already worked, but only as a
process-global arrangement: a hand-made subscription pointed at the receiver and
the corpus came from the connector's `IngestionSpec` plus a global
`CF_INGEST_SINK_CORPUS_SUFFIX`, so two pipelines over one connector could not
write to different corpora. The pipeline's `config.corpus` now rides in the
envelope and the receiver honours it as an override — which also means a
pipeline needs **no webhook subscription at all**. If a legacy subscription for
the same connector is still enabled it will deliver the same run a second time
(into the suffixed corpus); disable it once the pipeline owns the flow.

**Not yet wired** (both stay in the registry and resolve to `skipped`, so a
pipeline may reference them without failing):

- **`event-topic`** — `northbound-events` already accepts
  `POST /v1/events/publish` with an `EventEnvelope`, so this needs only a
  settings entry (`CF_CONTROL_EVENTS_URL`) plus a client on the lazy
  `ingestion_client` pattern. No Kafka producer required in the control plane.
- **`outbound-webhook`** — delivery is Kafka-consumer driven, not HTTP:
  `northbound-webhooks` exposes only subscription CRUD and owns the
  per-subscription secret, and its `DeliveryConsumer` picks envelopes off
  `cf.events.*`. So it is really *event-topic plus a managed subscription* —
  publish the envelope as above, and reconcile one subscription per pipeline
  sink (`POST /v1/webhooks/subscriptions`). The subscription lifecycle, not the
  send, is the work.

Both therefore fall out of the same publish step, which makes `event-topic` the
natural next sink to land.

### 4.2 The write sink and its approval gate, as built (P4)

`connection.write` is the first sink whose failure mode is *a change in someone
else's system*. Every design choice below follows from that: a read sink that
misfires wastes a call, a write sink that misfires files 400 incidents.

**Records become inputs through an explicit map.** Open question 4 asked
template vs JSONata vs explicit map; the answer is a `map` object of
mustache-style placeholders, resolved per record:

```json
{ "sink_type": "connection.write",
  "config": {
    "connection_id": "…", "capability": "create_incident",
    "map": { "short_description": "{{summary}}",
             "caller_id":         "{{assignee.email}}",
             "urgency":           "{{priority}}",
             "correlation_id":    "cf-{{sys_id}}" } } }
```

A placeholder standing **alone** in a string yields the source value with its
type intact (`"{{count}}"` → `7`, not `"7"`); mixed with literal text it
interpolates (`"cf-{{sys_id}}"`). Dotted paths walk nested objects and index
lists (`items.0.id`). No expression language, no filters, no arithmetic — a
mapping is a *binding*, and a missing field is an error rather than an empty
string, because silently writing `short_description: ""` into a target system
is worse than not writing at all. An empty/absent `map` sends the record
through unchanged.

**One run per record, and the runs are leaves.** Each rendered payload becomes
its own `RunRecord` dispatched through `northbound-rest`
(`POST /v1/connections/{name}/actions/{capability}`) with an
`Idempotency-Key` derived from `(pipeline run, sink, capability, index)` — so a
re-delivered result or a retried tick cannot double-write. The deliverer then
polls each run to terminal and reports `ok` only for the ones that actually
succeeded; a target failure surfaces as a `failed` delivery with the run ids,
not as a silent success. These runs deliberately carry **no**
`pipeline_run_id`: that back-link is what makes `apply_fan_out` fan out, and
setting it would make each write re-trigger the pipeline.

**Two caps, both refusing rather than truncating.** `config.max_writes`
(default 25, ceiling 500, also `CF_CONTROL_PIPELINE_MAX_WRITES`) is checked
against the record count *before* anything is dispatched, and an oversized
batch fails the delivery whole. Writing the first 25 of 300 records would leave
the target half-updated with no way to name which half.

**Validated at save time, not at 3 a.m.** Creating a pipeline resolves the
target connection in the caller's tenant, looks the capability up in the pinned
manifest, and refuses a read-only classification, an unknown capability, a
non-object `map`, or an out-of-range `max_writes`. When the pinned version is
not in the local registry the manifest check is skipped rather than guessed —
an instance may legitimately run a version this control plane never published,
and the delivery-time guards are the backstop.

#### The approval gate

A write may require a human. Three sources decide, most specific last: the
deployment switch `CF_CONTROL_PIPELINE_REQUIRE_APPROVAL_FOR_WRITES`, the sink's
own `config.require_approval`, and the target capability's declared `gate`. The
manifest wins when it asks for *more* — a connector author who marked a
capability `human`/`jit` has said it must never run unattended, and a pipeline
config cannot opt out of that.

The wait is **not** inline. Fan-out runs inside the Kafka results consumer, the
event consumer, and `PATCH /v1/runs/{id}`; a 15-minute approval TTL would stall
a consumer for a quarter of an hour, and a restart mid-wait would lose the run.
So the gate is two-phase:

```
first pass   render payloads ─▶ digest them ─▶ POST /v1/approvals
             │                                 (card carries pipeline name,
             │                                  target connection, record
             │                                  count, one sample payload)
             ▼
   PipelineRun.status = awaiting_approval
   sink_delivery[i]   = { status: awaiting_approval, approval_request_id }
   nothing written, fan-out returns immediately

   ── human decides, minutes later, possibly after a restart ──

second pass  PipelineApprovalReconciler tick (every 10s)
             │  list_pipeline_runs(status=awaiting_approval)   ← SQL-filtered
             │  GET /v1/approvals/{id}/decision
             │     404 → still pending → check expires_at → keep waiting
             │     denied / timed out / expired / gone → failed, 0 written
             │     unreachable → keep waiting (unknown ≠ permission)
             ▼  granted
             re-read the approval's payload_digest, re-render, compare
             │  mismatch → failed (a grant authorises *this* write, not *a* write)
             ▼  match
             deliver_one(…, approval_grant=verified) → dispatch + poll
             sink_delivery[i] = { status: ok, count, run_ids, approval_request_id }
```

Three things this shape buys:

- **Durability over restarts** — the parked state is a row, not a coroutine, so
  a decision taken after a redeploy still lands. This is exactly what the
  in-process `GateResolver` wait says it does *not* provide.
- **A grant is bound to a payload.** The approval carries a sha256 over the
  canonicalised rendered payloads; the resume re-computes it. Without that, a
  grant would authorise *an* action on a connection, and anything that changed
  the source records between the two passes would ride in on an old approval.
- **Every unhappy path fails closed.** Denied, timed out, expired, service
  unreachable, digest mismatch, malformed decision, approval deleted, sink
  edited mid-wait — all end `failed` with nothing written. The only path that
  writes is an explicit, matching grant. A missing gateway
  (`CF_CONTROL_APPROVALS_URL` unset) refuses a sink that asks for approval
  rather than waving it through.

The signed grant token is deliberately unused here. It exists so the *worker*
can trust a grant arriving over a bus it does not control; this module asks the
approvals service directly, so the response is the authority.

**The decision endpoint is now authenticated.** `POST /v1/approvals/{id}/decision`
previously trusted the `approver_subject` in the body — anyone who could reach
it could approve anything as anyone. It now runs `cf-auth` in either mode:
`dev` (unauthenticated, local only) or `keycloak`, where the approver identity
comes from the verified token rather than the body, a `cf:approvals:decide`
scope is required, and the token's tenant must match the request's
(`CF_APPROVALS_AUTH_MODE`, `CF_APPROVALS_KEYCLOAK_ISSUER`,
`CF_APPROVALS_KEYCLOAK_AUDIENCE`). Claiming someone else's subject is a 403.

#### Configuration

| Setting | Default | What it does |
|---|---|---|
| `CF_CONTROL_PIPELINE_MAX_WRITES` | `25` | fan-out cap when a sink sets none |
| `CF_CONTROL_PIPELINE_WRITE_TIMEOUT_SECONDS` | `60` | how long to poll one write run to terminal |
| `CF_CONTROL_PIPELINE_REQUIRE_APPROVAL_FOR_WRITES` | `false` | gate **every** write, whatever the sink says |
| `CF_CONTROL_PIPELINE_APPROVAL_TICK_SECONDS` | `10` | reconciler sweep interval |
| `CF_CONTROL_APPROVALS_URL` | — | unset ⇒ sinks needing approval are refused |

#### Verified end-to-end

On the local stack (Keycloak mode, `aws-s3` standing in for a write lane since
no built connector yet ships one — see below): a `list_objects` source produced
3 records; the gated sink parked the run `awaiting_approval` with an approval
card naming the pipeline, the target connection, `records: 3` and a sample
payload, and **no** action call was dispatched; granting it advanced the run to
`succeeded` on the next reconciler tick with 3 target runs, each carrying its
own interpolated `{"key": …}` input; a second run of the same pipeline, denied,
ended `failed` with `approval … denied: not this time` in the DLQ and the
dispatch count still at 3. The `max_writes` cap refused a 3-record batch
against `max_writes: 2` before dispatching anything.

**The remaining gap is connector-side, not pipeline-side.** No built connector
declares a `Classification.WRITE`/`ACTION` capability yet: the read-only ones
are marked `READ` (and correctly refused by the validator), the rest leave
`classification` unset. `email-smtp.send_email`, `monitoring-apm.acknowledge_alert`,
`firewall.set_rule_status` and ~20 others are action-shaped in code but
unclassified, and ServiceNow has no write lane at all. Marking those manifests
— and adding `servicenow.create_incident` / `create_change` — is what turns
this sink from working machinery into a working *integration* (tracked in
[master-records](../master-records/README.md)).

### 4.3 The governed steps, as built (P5)

P1 persisted a pipeline's `steps` and validated their shape. Nothing read them.
P5 executes them, in one place: `pipeline_steps.apply_steps()`, called from
`fan_out()` **once, before the sink loop**.

**Once, before the loop** — not per sink. A per-sink transform would mean the
memory corpus and the downstream ticket disagreed about what the source said,
and "which copy of this record is the real one?" is not a question an audit
should have to ask.

**In-process, against the same libraries ingestion uses.** `services/dlp` is a
thin HTTP wrapper over `libs/cf-dlp`; calling it would put a network dependency
in the middle of a governance decision, where a timeout leaves the engine unable
to say whether a record is safe. The ingestion lane made the same call for the
same reason, and sharing the functions is what makes the two lanes' verdicts
identical rather than merely similar.

**Refusal is per record, and it drops the whole record.** A `REFUSE` on one
field cannot be fixed by blanking that field — the profile said this content
must not leave the platform, and delivering the rest of the record ships it
minus the evidence that it should not have gone. Siblings continue, and the
count lands in `steps_applied`.

**A broken step fails the whole fan-out.** Sinks are isolated from each other;
steps are deliberately *not* isolated from the run. A misconfigured governance
step means nobody knows whether the records are safe, and skipping it would make
"misspell the profile name" a way to turn DLP off. So a `StepError` marks every
sink `failed` and delivers nothing, and the same validation runs at
`POST /v1/pipelines` time so the typo is a 400 in the form instead of a
3 a.m. non-delivery.

**Steps are pure, and that is load-bearing.** The P4 approval reconciler
re-runs them on the resume pass to reproduce the payloads the approver was shown.
Had it delivered the raw records instead, the digest would not match and a write
a human explicitly granted would fail closed — the worst outcome available,
since it looks like a policy refusal rather than a bug. Determinism is cheaper
than persisting a second copy of every record, so no step may use a clock, the
network, or randomness.

#### The classification hand-off (the subtle one)

Ordering hides a trap, twice. Redaction destroys the evidence classification
depends on: redact an SSN and a later regex scan finds nothing, so a genuinely
PII document gets labelled `internal` — **governance weakening the label it was
added to protect**.

It appears at two levels, and both are handled the same way — an earlier verdict
is merged as one more signal, strictest wins, so a later stage can raise a class
but never lower it:

1. *Within* a pipeline. A `classify` declared after a `dlp` still sees the
   record as it *arrived*. The engine keeps the originals rather than trusting
   authors to order steps correctly, so `[dlp, classify]` and
   `[classify, dlp]` produce the same class.
2. *Between* the pipeline and the memory lane. `ingestion-webhook-sink` re-runs
   the full governed transform, by which point the records may already be
   redacted. So the envelope carries `payload.data_classes`, index-aligned with
   `payload.records`, and `cf_parse.classify` accepts it as a `declared` signal.
   The receiver is defensive about it — a short list, a null, or an unknown
   class degrades to local classification rather than failing the batch, because
   a lost signal costs one document a weaker label while an exception costs
   every document in the delivery.

The verdict is **never written into the record**. Records flow on to
`connection.write` sinks, and a pass-through mapping would post a platform field
into someone else's ticketing system.

#### What a run records

`PipelineRunRecord.steps_applied` (new nullable JSON column, migration
`20250721_0009`) holds one row per step:

```json
[ { "type": "classify", "records_in": 12, "records_out": 12,
    "classified": { "pii": 3, "internal": 9 } },
  { "type": "dlp", "records_in": 12, "records_out": 11,
    "refused": 1, "redacted": 3, "detail": "profile=strict; refused: PHI" } ]
```

Recorded rather than only logged because a governance step *removes data*: a run
that refused 3 of 12 records is indistinguishable, from the sink's side, from a
source that produced 9. Without this, "why is yesterday missing from my corpus?"
has no answer. Runs that predate P5 read back `[]` — the column is nullable and
deliberately not backfilled, since an empty list would assert they ran zero
steps rather than that nobody was looking.

### 4.6 Durability — surviving an interrupted run

P3 gave the schedule loop a durability guarantee, but it only covered *firing* a
pipeline, not completing one. Everything after dispatch was best-effort, and a
pipeline run could be stranded at `running` for ever. Three distinct windows led
there, and only one of them needed a crash:

| Window | What happened | Why nothing recovered it |
| --- | --- | --- |
| Swallowed error | The final `update_pipeline_run` (or anything else in the fan-out) raised | `apply_fan_out` catches every exception *by design* — it must never kill the Kafka consume loop or fail a caller's request — so the failure produced a log line and nothing more |
| Lost trigger | Process died between recording the source run terminal and writing the sink outcomes | `RunResultsConsumer` runs with `enable_auto_commit=True`, so the offset advances on a timer rather than after the handler; the completion message was already acknowledged |
| Orphaned run | Interruption between `create_pipeline_run` and `create_run`, or a dispatch that never reached the runtime plane | The pipeline run row is written *first*, in its own transaction, so a run can exist with no source that will ever complete |

The first is the most common in practice: a transient Postgres blip is enough,
no process death required.

#### Resumable fan-out

Per-sink outcomes are checkpointed as they land rather than written once at the
end, and a re-drive adopts them instead of re-delivering. This is a prerequisite,
not a nicety: previously the re-entry guard keyed off `finished_at`, which an
interrupted fan-out leaves `None`, so replaying one re-delivered *every* sink —
including those whose side effects had already happened. Downstream protection
was uneven (`connection.write` derives deterministic per-record idempotency keys,
but the memory sinks lean on an in-process `SeenStore` in the receiver that a
restart clears), so recovery without this would have been worse than the stall.

Only `pending` counts as unattempted. A stored `failed`, `skipped` or
`awaiting_approval` row is left alone: re-running a failed side-effecting sink
would quietly convert the engine's no-automatic-retry contract into a retry, and
re-entering one parked on an approval would open a second request for work
already awaiting a human. Because the rows are positional, a resume also checks
that the stored `sink_type` still matches — a pipeline edited mid-flight must not
credit one sink with another's delivery.

#### The stall reconciler

`control_plane_api.pipeline_stalls.PipelineStallReconciler` sweeps for `running`
runs and decides one of three things per run: leave it alone, re-drive the
fan-out, or write it off with a reason. Shaped deliberately like P3's schedule
loop and P4's approval reconciler — a periodic sweep over durable state — because
a stalled run is a *row*, so the fix is a query, not a resurrected coroutine, and
an operator should not have to learn a third recovery mechanism.

Two properties make it safe to run on every replica:

- **Claiming.** Work is taken with `claim_pipeline_runs_for_reconcile`, which
  advances `next_reconcile_at` under a compare-and-set on the value it read — the
  same trick `pipelines.next_run_at` uses for scheduling. Of two replicas ticking
  at the same instant exactly one wins a given run. Claiming *is* the lease, so a
  replica that dies holding one delays recovery rather than parking it. The P4
  approval reconciler now shares this claim; it previously used a plain list, so
  two replicas could both resume the same granted write.
- **A bounded budget.** `reconcile_attempts` counts *recovery* attempts, and the
  count plus its backoff is persisted **before** the attempt runs, so an attempt
  that dies mid-flight still counts. A run that exhausts the budget is failed with
  `error_type="reconcile_exhausted"` rather than retried for ever. An inspection
  that finds a run healthy costs nothing from the budget, so a slow pipeline is
  never mistaken for a broken one.

Both fields live on `pipeline_runs` (migration `20250722_0010`), with `NULL`
`next_reconcile_at` meaning "eligible now" — which is what every pre-existing row
correctly means, so nothing needed backfilling.

Two cases are judged unrecoverable on the first look, and fail immediately with
an accurate reason instead of burning the budget and then reporting the wrong
one. Both were found on the live stack the moment the reconciler first ran:

- **The pipeline was deleted** while a run was in flight — there is no sink list
  left to resolve, so retrying cannot help (`error_type="pipeline_deleted"`).
- **The source run never completed**, either because it was never recorded or
  because it sat non-terminal past `pipeline_stall_dispatch_deadline_seconds`
  (`error_type="source_run_never_completed"`). That deadline is hours, not
  minutes, because wrongly failing a healthy long-running source is worse than
  recovering a dead one late.

A run whose source run is missing the `pipeline_run_id` back-link is *not* in
that category. `apply_fan_out` normally follows that back-link to decide which
pipeline run to finalise, and returns silently when it is absent — so such a run
would be re-driven ineffectually and then reported as exhausted, despite every
record needed to deliver it being present. The reconciler arrives from the other
direction, already holding the pipeline run, so it names it explicitly. Callers
on the completion path must not: the back-link is what distinguishes a pipeline
source run from a plain `:execute`.

#### Tuning

| Setting | Default | What it controls |
| --- | --- | --- |
| `CF_CONTROL_PIPELINE_STALL_RECONCILE_ENABLED` | `true` | Off leaves stalled runs exactly as they are, for inspection — they then never complete |
| `CF_CONTROL_PIPELINE_STALL_TICK_SECONDS` | `30` | Sweep interval, and the base of the exponential backoff |
| `CF_CONTROL_PIPELINE_STALL_GRACE_SECONDS` | `120` | How long a run may sit at `running` before it is even a candidate; inside this window a `running` run is simply healthy |
| `CF_CONTROL_PIPELINE_STALL_DISPATCH_DEADLINE_SECONDS` | `21600` (6h) | How long to wait for a source run to reach any terminal state before concluding it was never dispatched |
| `CF_CONTROL_PIPELINE_STALL_MAX_ATTEMPTS` | `5` | Recovery attempts before a run is written off |

### 4.7 Durability — exactly one run per trigger

§4.6 makes a run that *started* recoverable. It says nothing about whether a
trigger produces exactly one run, and that is a separate guarantee with its own
two windows — one losing a run, one duplicating it. Both live on the trigger
side, before there is a pipeline run for a reconciler to find.

| Window | What happened | Why nothing recovered it |
| --- | --- | --- |
| Lost tick | Process died between `claim_due_pipelines` and `create_pipeline_run` | The claim advances `next_run_at` — that is what makes firing exactly-once — and in doing so erases the evidence that a tick was owed. No run row was ever written, so no sweep over *runs* could find it: the schedule silently skipped a beat |
| Duplicated event | The event consumer fanned out, then died before its offset committed | `cf.events.*` is at-least-once and the bus commits *after* the handler, so the envelope is redelivered — and with no identity attached, that produced a *second* pipeline run delivering the same records, doubling every sink's side effects |

Note which way each fails. The claim guarantees no *double* fire, and the price
is that a crash at the wrong moment makes it a *missed* fire. The event lane is
the mirror image: nothing is ever lost, and the price is duplication.

#### One identity closes both

Both are fixed by naming what fired a run, rather than when: `pipeline_runs.
trigger_key`, unique per pipeline (`uq_pipeline_run_trigger_key`).

- An **event** run is keyed by the producer's `idempotency_key` when it has one —
  its own statement about what the event *is*, which survives a re-publish under
  a fresh envelope id — falling back to the envelope `id`. A redelivery then
  collides instead of running, and the trigger treats that as success, because
  the records were already delivered on the first pass. An envelope with neither
  still runs: a possible duplicate beats dropping an event on a guess about its
  identity.
- A **schedule** run is keyed by the due-time it consumed, so two attempts at one
  tick collide while consecutive ticks stay distinct.

The constraint lives in the schema rather than in an in-process cache for the
reason the window exists at all: the duplicate arrives precisely when the process
that would have remembered it has died. It is a unique *index* rather than a
`UniqueConstraint` because adding a constraint to an existing table is an `ALTER`
SQLite cannot do, which would force the migration into batch mode's
copy-and-move. `NULL`s do not conflict in either backend, which is what leaves
manual runs — where a human asking twice means twice — unconstrained.

#### Recovering the lost tick

`pipelines.pending_tick_at` holds a tick that has been claimed but whose run does
not yet exist, stamped with the consumed due-time *in the same statement* as the
claim. The schedule loop clears it once the firing has reached any conclusion —
started, skipped for a missing connection, or failed outright — so a stamp that
outlives the grace period (`DEFAULT_ABANDON_AFTER_SECONDS`, 60s) means one thing
only: the process died mid-firing. Each tick sweeps those first and re-fires
them.

The re-fire needs no lease, and this is the point of reusing one mechanism: the
recovered run carries the tick's own due-time as its `trigger_key`, so if the
crash actually landed *after* the run row, or if two replicas both attempt the
recovery, the loser collides and stops. A tick can therefore be retried freely
without risking the double-delivery that made recovery dangerous in the first
place.

`update_pipeline` deliberately does not write `pending_tick_at`. A `PATCH`
carrying a record read moments before a claim would otherwise clear the stamp and
lose the very scheduled run it exists to protect.

#### What is still not covered

This closes the windows above; it is not workflow-level durability. Specifically:

- **A lost *run completion* is still recovered rather than prevented.** §4.7
  removes the duplicate-run risk from *event* redelivery, but the results
  consumer's own offsets still advance on a timer (`enable_auto_commit=True`), so
  a lost completion is repaired by §4.6's sweep rather than never lost.
  Committing after the handler would close that at the source, and is now safe to
  do — replay resumes rather than repeats — but it needs a poison-message policy
  first, since exceptions are currently swallowed precisely so that a bad message
  cannot block the partition.
- **A re-fired tick runs late, and the schedule does not "catch up".** Recovery
  restores the missed execution, not the moment it was meant to run at. A
  pipeline that must not run outside a window needs that expressed in its source
  input rather than inferred from the trigger.
- **A run interrupted mid-sink can still duplicate that one sink's side
  effects.** Checkpointing records a sink's outcome *after* it returns, so a
  delivery cut short between "the target accepted it" and "we wrote that down"
  is retried. Per-record idempotency keys make this benign for
  `connection.write`; for the memory lane it depends on the receiver's
  `SeenStore` still holding the event id.
- **Temporal remains unused for pipelines**, deliberately. It would supply replay
  and retry for free, but it does not remove the need for resumable, idempotent
  deliveries, and the completion signal still arrives over Kafka — so a workflow
  would have to park on an external signal bridged in from a consumer, to obtain
  durability a claimed row already provides.

---

## 5. Governance, security, isolation
- **Secrets never touch the pipeline record** — connector *and* sink creds live in
  Vault; the pipeline stores only `vault://…#field`.
- **Governed steps stay governed** — ✅ built (P5, §4.3). A pipeline's `dlp` /
  `classify` steps run before **every** sink, including `connection.write` and
  the raw ones, so a pipeline can no longer forward PII into another system just
  because that sink predates governance. The builder cannot bypass it: a step
  that will not run fails the save, and one that fails at run time delivers
  nothing rather than being skipped. Chunking, citations and ACL remain inside
  the ingestion lane, where a parsed document exists to apply them to.
- **Runs on demand** — a pipeline holds no live connection; it writes only during a
  triggered run → no standing egress.
- **Approvals** — ✅ built (P4, §4.2): a `connection.write` sink can require a
  `services/approvals` grant before it executes, bound to a digest of the exact
  payloads the approver was shown, resumed by a background reconciler so the
  decision survives a restart. This is where human-in-the-loop / SoD gating
  lives for the whole platform.
- **Tenant isolation & RBAC** — pipeline, source instance, sink namespaces, secret
  paths all tenant-keyed. Saving needs `connectors:write` (+ `secrets:write`);
  running needs `connectors:execute` / `runs:read`
  ([users-and-auth.md](../deployment/users-and-auth.md)).

---

## 6. Worked examples

**A. Scheduled ingest (pull-shaped source, memory sink)**
`schedule(0 */6 * * *)` → `aws-s3.sync_objects` → `classify` · `dlp` → `cognee`,
which then chunks and cites inside the ingestion lane.
*Replaces the process-global `CF_INGEST_MEMORY_BACKEND` with a per-pipeline sink.*

**B. Event-driven, bi-directional (the unlock)**
`event(servicenow.ingest_events)` → normalize → **fan-out**:
(i) `cognee` (governed memory) **and**
(ii) `connection.write: slack-ops.post_message` (notify), and
(iii) `connection.write: servicenow.create_change` behind an approval gate.
The pipeline half of this ships (P4, §4.2); it waits only on those connectors
declaring their write capabilities.

**C. Manual test run**
`manual` → any source capability → `outbound-webhook`. Driven from the pipeline's
**Test tab** (REST poll + MCP `tools/call`) per [`connector-sink.md` §5](./connector-sink.md).

---

## 7. Where we are — what we can build (the "take a tab" assessment)

| Building block | State today | Net-new work |
|---|---|---|
| Connections (source) + Vault + secrets | ✅ built | — |
| Runs (source execution) | ✅ built | — |
| Memory sink (Cognee/inmemory) | ✅ built, **per-pipeline** (P2 §4.1) | — |
| Outbound webhook sink (HMAC/retry/DLQ) | ✅ built | expose as a pipeline sink type (needs per-sink subscription) |
| Event-topic sink / republish | ✅ built | expose as a pipeline sink type (needs a control-plane producer) |
| Inbound events (trigger) | ✅ built + **bound to pipelines** (P3) | — |
| Schedule (trigger) | ✅ built (P3) — net-new loop; `services/scheduler` turned out to be a dispatch gateway, not a cron engine | — |
| DLP / classify steps | ✅ built as pipeline steps (P5 §4.3) — run before every sink | `chunk`/`cite`/`ACL` stay in the ingestion lane by design |
| **`connection.write` sink** | ✅ built (P4) — 🟡 no connector declares a Write/Action capability yet | classify the action-shaped capabilities; add ServiceNow writes |
| **Approval gating for writes** | ✅ built (P4) — decision endpoint now authenticated | wire the *runtime* `GateResolver` for `:execute` runs (still unwired) |
| **Sink registry** (`/v1/sinks/types`) | ✅ built (P0) | 19 sink types (6 available), `kind`/`status` filters |
| **Pipeline resource** (`/v1/pipelines` + `:run`) | ✅ built (P1), `PATCH` added in P6 | definition + PipelineRun store + manual trigger |
| **Sink fan-out orchestrator** | ✅ built (P2) | memory family wired; §4.1 |
| **Automatic triggers** (schedule + event) | ✅ built (P3) | claim-based scheduling; pattern-subscribed event consumer; §3.1 |
| **Governed step engine** | ✅ built (P5) | `dlp` + `classify`, recorded per run; §4.3 |
| **`/pipelines` console + canvas** | ✅ built (P6) | list, fixed-topology canvas, builder, detail + Test tab |
| **Template catalogue** (`/v1/pipeline-templates`) | ✅ built (P7 §8.2) | static, read-only; pre-fills the builder. Ships "S3 → Cognee" |

**Read of it:** ~70% of the substrate existed. The genuinely new pieces were a
**sink registry** (P0), a **pipeline resource + thin orchestrator** (P1),
**per-pipeline sink resolution** (P2), the **automatic triggers** (P3), the
**write sink + approval gate** (P4), the **step engine** (P5), the
**console** (P6), and the **template catalogue** (P7).

Three substrate assumptions did *not* hold:

- The schedule trigger had no engine to bind to. `services/scheduler`
  rate-limits dispatch and Temporal Schedules live in the ingestion worker, so
  P3 built the firing loop itself (§3.1).
- The approvals plane was built but **nobody had ever asked it for permission**:
  no HTTP client existed (only a Protocol and a test fake), the runtime
  `GateResolver` was never wired at boot, nothing populated
  `RunRequest.gate_requirement`, and the decision endpoint was unauthenticated.
  P4 supplied the client, the caller, and the authentication — but only for
  *pipeline writes*. Gating an ordinary `:execute` run is still unwired.
- "DLP and classify already exist, just wire them up" understated P5. The
  functions did exist and are reused verbatim, but composing them safely meant
  confronting a hazard neither lane had on its own: redaction destroys the
  evidence classification reads, so adding DLP to a pipeline would have
  *downgraded* its sensitivity labels. Fixing that needed a new `declared`
  signal in `cf_parse.classify` and a new field on the memory envelope (§4.3).

---

## 8. Phased build plan

| Phase | Deliverable | Depends on |
|---|---|---|
| **P0** ✅ | Sink registry `GET /v1/sinks/types` seeded from `sink.md` §3–4 (`control-plane-api`, `routers/sinks.py`) | — |
| **P1** ✅ | `POST/GET/DELETE /v1/pipelines` + `:run`; persist trigger + source + sinks; PipelineRun store | P0 |
| **P2** ✅ | Per-pipeline **sink resolution** + fan-out at run time (§4.1); memory sinks take their corpus from the pipeline | P1 |
| **P3** ✅ | Triggers: manual `:run` (P1), **schedule** (claim-based loop), **event** (`cf.events.*` pattern consumer) — §3.1 | P1 |
| **P4** ✅ | **`connection.write` sink** — `{{field}}` mapping, per-record fan-out with a cap, poll to terminal — + two-phase **approval gating** and an authenticated decision endpoint (§4.2) | P1 |
| **P5** ✅ | Reusable governed **steps** — `dlp` (redact/refuse) + `classify`, run once before every sink, recorded on the run, with the classification hand-off into the memory lane (§4.3) | P1 |
| **P6** ✅ | Console: `/pipelines` list, **fixed-topology** React-Flow canvas, builder (`new` / `$id/edit`), detail page with **Test tab** — plus `PATCH /v1/pipelines/{id}` and tenant-scoped item routes (§8.1) | P0–P5, `connector-sink.md` |
| **P7** ✅ | **Templates** — static catalogue at `GET /v1/pipeline-templates`, gallery on `/pipelines`, `?template=<id>` pre-fills the builder (§8.2). Ships "S3 → Cognee" | P1–P6 |
| **P8** ✅ | **Run durability** — checkpointed, resumable fan-out + a claim-based stall reconciler with bounded retries; the approval reconciler moved onto the shared claim (§4.6) | P2, P4 |
| **P9** ✅ | **Trigger durability** — `trigger_key` unique per pipeline, so a redelivered event cannot run twice; `pending_tick_at` makes an interrupted schedule firing detectable and re-fireable (§4.7) | P3, P8 |

### 8.1 What P6 shipped

The canvas is **derived, not drawn**. A pipeline is a linear chain that fans out
at the end, and there is no way to express two sources, a mid-chain branch, or a
sink feeding a sink. A free-form editor would let an operator draw all three and
then fail on save, so nodes are laid out from the pipeline itself: not draggable,
edges not redrawable. What the operator *can* do is click a node to configure it
and add or remove steps and sinks — every graph the canvas can produce is one the
server accepts.

Server-side, P6 needed two things beyond the read APIs P1–P5 already exposed:

- **`PATCH /v1/pipelines/{id}`** — sparse, so the console can save one edited
  node without resending the graph. Every supplied field is re-validated exactly
  as at create time: a pipeline that could not be created must not be reachable
  by editing one that could. Changing the trigger recomputes `next_run_at`, which
  is what moves a pipeline into or out of the P3 schedule loop.
- **Tenant-scoped item routes.** The collection list was always scoped, but
  `GET`/`:run`/`DELETE` resolved a pipeline by id alone — and P6 is what puts
  those ids in console URLs. They now answer **404** for another tenant's
  pipeline rather than 403, so the reply does not confirm the id exists.

`connection.write` was also added to the sink registry: the pipelines router had
always accepted it, but it was absent from `GET /v1/sinks/types`, so the palette
could not offer the one sink that makes a pipeline bi-directional.

### 8.2 What P7 shipped

A **template** is a pre-wired definition — trigger, source capability, governed
steps, sinks — with everything tenant-specific left blank. It exists because the
P6 builder asks four questions before anything runs, and "sync my S3 bucket into
memory" has one right answer to three of them.

Three decisions shaped it:

- **Not a resource.** Templates are static, tenant-independent and read-only,
  exactly like the P0 sink registry: no table, no migration, no CRUD. Picking one
  pre-fills the builder *client-side*; what follows is an ordinary
  `POST /v1/pipelines`. So a template can never drift from the pipeline it
  produced — the pipeline stops being an instance of anything the moment it is
  created, which is also why there is no "update from template" to reason about.
- **Blank, not guessed.** A template never invents a `connection_id` or a corpus
  name. Both are fields where a plausible default is actively harmful: a guessed
  connection reads the wrong system, and a guessed corpus pools two tenants' data
  into one namespace on first save. `requires` says in prose what the operator
  must supply, and `source_package` lets the console say "you have no
  `aws-s3` connection yet" *before* opening the builder.
- **Must be creatable.** Every entry is walked through the same validators the
  create endpoint uses — `pipeline_steps.validate_steps`, the sink registry, and
  the schedule parser. A template that cannot be saved is worse than no template:
  it teaches an operator that the builder is broken.

Shipped catalogue: **S3 → Cognee** — `sync_objects` on a 15-minute schedule,
`dlp(strict)` then `classify(internal)`, into the `cognee` memory sink. The step
order is deliberate and is the reverse of how it reads: redaction destroys the
evidence classification depends on (§4.3).

**Why `/v1/pipeline-templates` and not `/v1/pipelines/templates`.** The nested
path was built first and the OpenAPI contract fuzz rejected it. `PipelineIdPath`
matches any `[A-Za-z0-9_-]+`, so nesting makes `templates` a reserved pipeline
id: `GET` can be rescued by declaring the literal before the item route, but
`PATCH` and `DELETE` have no literal to declare and fall through to "update the
pipeline called templates", answering 422/404 where the method contract requires
405. Declaration order only fixes the one method you thought about. A sibling path
has no collision for any method — and templates are not a sub-collection of
pipelines anyway, since they outlive every pipeline made from them. Two tests
keep it there: one asserts the nested path is *not* the catalogue, one asserts
`POST`/`PATCH`/`DELETE` answer 405.

---

## 9. Open questions
1. **Sink conditionals** — steps are now ordered and sequential (P5 §4.3), but
   *sinks* still all run: "push to Slack only if the memory write succeeded" has
   no expression. Wanted, or is per-sink isolation the better default?
2. ~~**Explicit transform nodes**~~ — **answered in P5** (§4.3): `dlp` and
   `classify` are explicit, ordered steps that run before every sink;
   `chunk`/`cite`/`ACL` stay implicit inside the ingestion lane because they
   need a parsed document, not a record dict.
3. **Per-step vs per-run retries/DLQ** — likely per-step (webhook bridge already does this).
   Note P5 makes step *failure* fatal to the run by design, so this is about
   sink retries, not step retries.
4. ~~**`connection.write` field mapping**~~ — **answered in P4** (§4.2): an
   explicit `map` of `{{dotted.path}}` placeholders, type-preserving when a
   placeholder stands alone, erroring on a missing field. No expression
   language.
5. **Pipeline vs Ingestion overlap** — a scheduled S3→Cognee pipeline *is* today's ingestion lane; do pipelines subsume ingestion, or wrap it?
6. **Partial-batch policy for writes** — P4 refuses an oversized batch whole
   rather than writing a prefix. Is "write what fits, report the rest" ever the
   behaviour a tenant wants?
7. **Gating ordinary runs** — pipeline writes are now gated, but a direct
   `:execute` on a `human`/`jit` capability still executes unattended. Wiring
   `GateResolver` needs a producer that sets `gate_requirement`.
8. ~~**No pipeline update endpoint**~~ — **answered in P6** (§8.1):
   `PATCH /v1/pipelines/{id}` is routed and sparse, re-validating every supplied
   field exactly as at create time, so changing a sink or a step no longer means
   recreating the pipeline.
9. **Tenant DLP profiles are not reachable from a step** — a `dlp` step names one
   of the three shipped profiles (`strict`/`permissive`/`shadow`). The console's
   `/v1/dlp/policies` CRUD writes to a separate in-memory gateway store that
   neither `services/dlp` nor a step reads, so a custom profile cannot yet be
   named by a pipeline. Resolving profile-by-name against a persisted per-tenant
   policy is the follow-on.
10. **Double DLP on the memory path** — a pipeline's `dlp` step redacts, then the
   ingestion lane scans the redacted text again with the tenant's own profile.
   Harmless and cheap (the second pass finds nothing), and the classification
   hand-off keeps the labels correct, but the memory sink is the one place
   governance runs twice.
11. **Results-consumer offset policy** — P8 (§4.6) *recovers* a lost completion
   trigger; committing offsets after the handler would prevent it. Now safe to do
   since replay resumes rather than repeats, but it needs a poison-message policy
   first, because exceptions are currently swallowed precisely so one bad message
   cannot block the partition.
12. **Stalled runs are recovered but not surfaced** — the reconciler logs and, on
   giving up, records `error_type` on the run. There is no metric or console
   signal for "runs currently being recovered", so a pipeline that only ever
   completes on the second attempt looks healthy. A re-fired schedule tick
   (§4.7) has the same problem: it logs a warning and is otherwise invisible.
13. **The abandoned-tick grace is not configurable** — `DEFAULT_ABANDON_AFTER_SECONDS`
   is a constructor default rather than a setting, unlike every other recovery
   knob in §4.6. Fine while only a process death can leave a stamp set, but it
   should move into `settings.py` alongside the rest.
14. **Manual runs are deliberately un-deduped** — `trigger_key` is `NULL` for them,
   so a double-clicked "Run now" is two runs. Correct as a default, but the
   console could send a client-generated key to make a retried request idempotent
   without changing the model.

---

## 10. TL;DR
- Keep **Connectors / Connections** as the pull substrate (MCP + REST). Add a
  **Pipeline plane** for trigger-driven push.
- **Pipeline** (references Connections) : **PipelineRun** mirrors **Connection** : **Run**.
  A pipeline = `trigger → source → [governed steps] → sink(s)`, run **only when triggered**.
- Sinks include memory, webhook, event-topic, **and `connection.write`** (the
  bi-directional unlock) — governance is a pipeline **step** (`dlp` + `classify`,
  built in P5), solving the classification/approval gaps generically for *every*
  sink rather than only the memory lane.
- It **composes** existing services (scheduler, southbound-events, runtime-worker,
  northbound-webhooks, ingestion, dlp); net-new = **sink registry + pipeline
  resource + orchestrator + UI**.
- Call it the **Pipeline plane**, not "southbound" (avoids the existing north/south
  naming collision).

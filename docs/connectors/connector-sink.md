# Pipelines (connector → sink flows) + in-page test clients

**Status:** built — the console shipped in
[`pipelines.md`](./pipelines.md) P6 ([§8.1](./pipelines.md#81-what-p6-shipped)).
This doc remains the UX reference; §8 below records what of it landed.
**Companion docs:** [`sink.md`](./sink.md) (the sink taxonomy this builds on),
[`../deployment/connections.md`](../deployment/connections.md) (connections today),
[`connector_discovery.md`](./connector_discovery.md),
[`../web-console/UI.md`](../web-console/UI.md).

This document specifies a **pipeline-centric** connection builder — a React Flow
canvas where an operator wires **Trigger → Connector → Sink(s)** — and the
**MCP / REST test clients** embedded in the page to run it on demand.

## 0. The mental model: a sink is a pipeline step, not a standing attachment

The guiding principle (think Pinkfish-style integrations): **the sink write only
happens when a pipeline runs.** You compose a flow and nothing is written to the
sink until a **trigger** fires. The sink is the *terminal step of a pipeline*,
selected per-flow and resolved at run time — **not** a global, always-on backend.

This is a deliberate shift from the earlier connection-centric framing, where the
memory sink was one process-global choice (`CF_INGEST_MEMORY_BACKEND`). In the
pipeline model each flow declares its own sink step(s), and a run executes
`source → governed transform → sink` end to end, once.

```
 TRIGGER ─────▶  SOURCE step          ─▶  TRANSFORM (governed)      ─▶  SINK step(s)
 manual /        connector capability      chunk · DLP · classify        write to the
 schedule /      e.g. aws-s3.sync_objects  · cite · ACL                   selected sink,
 event                                     (Kind A/D only)                only on this run
```

Our runtime is **already run-based and on-demand**, so this fits cleanly — we
just expose the sink as a declared step rather than a global setting:

- **Tool plane** — a run exists only when triggered: scheduler → Kafka
  `cf.runs.*` → `runtime-worker` → `cf.results.*`. Nothing happens until fired.
- **Ingestion lane** — Temporal drives it, with a Schedule per corpus and an
  on-demand trigger API.
- **Events** — inbound vendor events (`southbound-events`) and the webhook bridge
  already turn an event into a run.

---

## 1. The idea in one picture

```
┌────────────────────────────  React Flow canvas  ────────────────────────────┐
│                                                                              │
│  ┌──────────┐      ┌───────────────┐      ┌────────────────┐                 │
│  │ TRIGGER  │ ───▶ │  CONNECTOR    │ ───▶ │   SINK  A       │  (memory: cognee)│
│  │ manual / │      │  (source)     │  │   │  ● config       │                 │
│  │ schedule │      │  aws-s3       │  │   └────────────────┘                 │
│  │ / event  │      │  ● creds      │  │   ┌────────────────┐                 │
│  └──────────┘      │  ● capability │  └─▶ │   SINK  B       │  (push: webhook) │
│                    └───────────────┘      │  ● config       │  ← fan-out       │
│         click → configure each node        └────────────────┘                 │
└──────────────────────────────────────────────────────────────────────────────┘
                                   │  Save
                                   ▼
        pipeline = { trigger, source(connector+creds+capability), sink steps[] }
                                   │  Run (trigger fires)
      ┌────────────────────────────┴────────────────────────────┐
      ▼                                                          ▼
 runtime-worker executes source → governed transform      sink steps run only now:
                                                           A: EnterpriseMemoryPort write
                                                           B: signed EventEnvelope push
```

A **pipeline** is the saved artifact. It reuses the connector **instance** that
exists today (source + `vault://` creds) and adds two new pieces: a **trigger**
and one or more **sink steps** (the edges). One source can **fan out** to several
sinks in the same run.

---

## 2. Vocabulary & how it maps to today

| Canvas concept | Backing primitive | Notes |
|----------------|-------------------|-------|
| **Trigger node** | *new* — manual / schedule / event | Manual = `:execute`; schedule = Temporal Schedule / scheduler; event = inbound event or webhook. |
| **Connector node** (source) | connector *instance* (`connector_instances`) | package + version + config + `vault://` secret refs. Created via `POST /v1/connectors`. |
| **Credentials** on the node | Vault KV `tenants/{t}/connectors/{pkg}/{conn}` | Written by `POST /v1/secrets/material`; the flow stores only `vault://…#field`. |
| **Sink node(s)** (steps) | one of the four kinds in [`sink.md`](./sink.md) | Memory (A) / stream (B) / push (C) / bridge (D). Multiple allowed per pipeline. |
| **Edge (route)** | *new* **pipeline step** | "when this pipeline runs, write the governed output to this sink". |
| **Pipeline (flow)** | *new* **pipeline** row = trigger + source ref + sink steps[] | The saved, runnable artifact. |

The genuinely new persistence is the **pipeline** (with its trigger and ordered
**sink steps**) plus a small **sink registry** for the palette. The connector
instance, Vault, and secrets flow already exist.

---

## 3. What we need to add

### 3.1 Sink registry (palette + schema)

Analogous to the connector package registry — metadata so the canvas can render a
sink node and its config form.

```jsonc
// GET /v1/sinks/types  ->  [ SinkType, … ]
{
  "id": "cognee",
  "kind": "memory",                 // memory | stream | push | bridge (sink.md §2)
  "display_name": "Cognee (knowledge graph)",
  "governed": true,                 // does the transform run before the write?
  "config_schema": { /* JSON Schema; rendered as the node form */ },
  "secret_fields": ["api_key"],     // written to Vault, referenced by vault://
  "runtime": "memory_backend"       // how the run resolves + invokes the sink
}
```

### 3.2 Pipeline + steps (the flow, the trigger, the edges)

```jsonc
// POST /v1/pipelines
{
  "name": "s3-accenture-to-graph",
  "tenant_id": "acme-eu",
  "source": {
    "connector_instance": "acme-s3-accenture",   // existing instance (or create inline)
    "capability": "sync_objects",
    "input": { "prefix": "ingest/" }
  },
  "trigger": {
    "type": "schedule",                            // manual | schedule | event
    "schedule": "0 */6 * * *",                     // (schedule) cron/interval
    "event": null                                  // (event) source topic / webhook sub
  },
  "sinks": [
    { "sink_type": "cognee", "corpus": "acme-eu/s3-accenture",
      "config": { "cognify": true,
                  "api_key": "vault://…/sinks/cognee/acme-graph#api_key" } },
    { "sink_type": "outbound-webhook",
      "config": { "url": "https://ops.example.com/hooks/cf",
                  "secret": "vault://…/sinks/webhook/ops#secret" } }
  ]
}
```

Runtime behaviour per trigger:

- **manual** — `POST /v1/pipelines/{id}:run` creates one run now (the "Run now"
  button and the REST test panel both use this).
- **schedule** — reconciles a Temporal Schedule (ingestion lane) or a scheduler
  entry (tool plane) that fires `:run` on the interval.
- **event** — an inbound event (`southbound-events`) or a webhook subscription is
  the trigger; each matching event fires one run.

Each run resolves the **sink steps** at execution time and writes to each — so
governed (Kind A/D) steps run the full pipeline before writing, and push/stream
(Kind C/B) steps deliver raw records. Fan-out = the run writes every sink step.

### 3.3 Reused endpoints (no change)

- `GET /v1/packages`, `…/versions` — connector palette + capabilities/secret fields.
- `POST /v1/secrets/material` — write connector *and* sink credentials to Vault → `vault://` refs.
- `POST /v1/connectors` / `:validate` / `:discover` — create/verify the source instance.
- `POST /v1/connectors/{id}:execute` + `GET /v1/runs/{run_id}` — the manual run + REST test client.
- `northbound-mcp` `tools/call` — the MCP test client.

---

## 4. The canvas UX (build a pipeline)

1. **Drop a Trigger node.** Pick manual / schedule / event; schedule shows a
   cron/interval field, event shows a source (topic or webhook subscription).
2. **Drop a Connector node.** Palette from `GET /v1/packages`; pin a version →
   its capabilities + `secret_fields`. Click → credential form; secrets go to
   `POST /v1/secrets/material` (returns `vault://…#field`).
3. **Choose the capability** on the connector node (the source action, e.g.
   `sync_objects` / `list_incidents`).
4. **Drop one or more Sink nodes.** Palette from `GET /v1/sinks/types`; each
   renders its `config_schema`; secret fields also go through `secrets/material`.
5. **Draw edges** Trigger → Connector → Sink(s). The UI validates kind
   compatibility (a governed corpus source can target memory sinks; a tool-only
   capability may only target push/stream).
6. **Save** → `POST /v1/pipelines` (creates the source instance if new, persists
   trigger + sink steps).
7. **Run** → `:run` (manual) or wait for the schedule/event. Node/edge badges
   turn green/red per step from the run result.

Tenant is the caller's `cf_tenant` (or `dev` when OIDC is off).

---

## 5. The page — embedded MCP & REST test clients

A pipeline's detail page (and the connection detail page) gains a **"Test" tab**
with two panels mirroring the runnable scripts in
[`clients/connectors/`](../../clients/connectors/), so an operator can run a
just-built pipeline without leaving the browser.

### 5.1 REST client panel (shows the async poll)

```
POST /v1/pipelines/{id}:run           (or /v1/connectors/{instance}:execute)
  → { "run_id": "…" }
loop: GET /v1/runs/{run_id}   until status ∈ {succeeded, failed}
```

UI shows the request, the returned `run_id`, a live status line while polling
(`queued → running → succeeded`), the final `records` / error, and **per-sink-step
delivery status** (which sink got the data). Making the async poll visible is the
whole point of the REST path.

### 5.2 MCP client panel (synchronous `tools/call`)

```
POST {northbound-mcp}/mcp   (JSON-RPC)
  method: "tools/call"
  params: { name: "aws-s3__get_object",
            arguments: { key: "…", connection: "{instance name}" } }
  → result (records)
```

Tool picker from the connection's exposed capabilities, arguments editor
pre-filled with the `connection` handle (the disambiguation the S3 client needs
when a tenant has multiple instances), raw JSON-RPC request, and response.

### 5.3 Auth & "Copy as script"

Both panels use the operator's session token (keycloak mode) or dev headers — no
secrets typed in the UI, the same posture as the CLI clients. Each panel offers
**Copy as CLI**, emitting the exact
`python3 clients/connectors/<c>/<mcp|rest>_client.py …` command for reproducibility.

---

## 6. End-to-end sequence (build → trigger → run)

```
Operator          Console (canvas)          Control-plane / MCP            Vault / Sinks
   │ drop trigger     │                          │                          │
   │ drop connector   │ GET /v1/packages         │                          │
   │ enter creds      │─────────────────────────▶│ POST /v1/secrets/material│──▶ write KV
   │ drop sink(s)     │ GET /v1/sinks/types      │◀── vault://…#field       │
   │ draw edges, Save │ POST /v1/pipelines       │  create pipeline+steps   │
   │                  │ (creates instance if new)│  reconcile schedule/event│
   │ ── trigger fires (manual :run / schedule / event) ──────────────────────│
   │                  │ :run → poll /v1/runs     │  run → runtime-worker ───▶│ vendor API
   │ Test ▸ REST/MCP  │                          │  → governed transform ───▶│ → SINK A (memory)
   │                  │                          │                           │ → SINK B (push)
```

For the run mechanics (scheduler → Kafka `cf.runs.*` → runtime-worker →
`cf.results.*`) see the per-connector MCP/REST pages under
[`docs/connectors/`](./) and the sources in
[`clients/connectors/`](../../clients/connectors/).

---

## 7. Governance, security, isolation

- **Secrets never touch the pipeline record.** Connector *and* sink credentials
  live in Vault; nodes carry only `vault://…#field`
  ([connections.md](../deployment/connections.md#2-how-vault-references-work)).
- **Governed steps stay governed.** Kind A/D sink steps run chunking, DLP refusal,
  classification, citations, and ACL enforcement before the write — the canvas
  cannot bypass it. Since P5 ([`pipelines.md` §4.3](./pipelines.md)) a pipeline's
  explicit `dlp` / `classify` steps run before **every** sink, so Kind B/C are no
  longer "raw records, consumer owns governance" whenever those steps are
  declared: they receive redacted records and refused ones are dropped. What
  Kind B/C still do not get is chunking, citations and ACL, which need a parsed
  document (per [`sink.md`](./sink.md) §2).
- **Runs on demand.** A pipeline holds no live connection; it writes only during a
  triggered run, so there is no standing egress or always-on sink attachment.
- **Tenant isolation.** Pipeline, instance, steps, secret paths, and sink
  namespaces/corpora are all tenant-keyed.
- **RBAC.** Saving a pipeline needs `connectors:write` (+ `secrets:write`);
  running/testing needs `connectors:execute` / `runs:read`
  ([users-and-auth.md](../deployment/users-and-auth.md#7-rbac--granting-a-user-access-to-a-tenant)).

---

## 8. Phased implementation

This doc's phases were written before the build plan in
[`pipelines.md` §8](./pipelines.md#8-phased-build-plan), which is now the
authoritative one; the numbering differs, so the status column names the phase
that actually delivered each item.

| Phase | Deliverable | Delivered by |
|-------|-------------|------------|
| **P0 — Sink registry** | `GET /v1/sinks/types` seeded from `sink.md` §3–4. | ✅ pipelines P0 |
| **P1 — Pipeline + steps** | `POST/GET/DELETE /v1/pipelines` (+`:run`); persist trigger + ordered sink steps; run resolves sink steps per-run. | ✅ pipelines P1 |
| **P2 — Per-run sink resolution** | Make the memory sink selectable per pipeline/corpus at run time (retire the process-global `CF_INGEST_MEMORY_BACKEND` for flows); enables fan-out. | ✅ pipelines P2 |
| **P3 — Canvas** | React Flow `/pipelines/new` (trigger + connector + sink nodes, edge validation, save). | ✅ pipelines P6, as a **fixed topology** — nodes are derived and laid out, not drawn, so edge validation is unnecessary rather than enforced |
| **P4 — Triggers** | Manual `:run`; schedule (Temporal/scheduler); event (inbound event / webhook subscription). | ✅ pipelines P1 (manual) + P3 (schedule, event) |
| **P5 — Test tab** | REST + MCP panels with live poll, per-sink status, "Copy as CLI". | 🟡 pipelines P6 — REST panel with live poll, per-sink delivery, and the P5 step audit; the MCP panel and "Copy as CLI" are still open (`/playground` covers MCP today) |
| **P6 — More sinks** | Add sinks per `sink.md` §4 (each = one registry entry + adapter for Kind A). | ⚪ not started — 6 of 19 registry entries are `available`; the rest list as `planned` |

---

## 9. Open questions

1. **Ordering / parallelism of sink steps** — fan-out runs all sinks; do we need
   ordered or conditional steps (e.g. only push if memory write succeeded)?
2. **Transforms as explicit nodes** — should chunking/DLP be a visible node, or
   stay implicit for governed sinks?
3. **Per-run vs per-step retries** — a push sink failing shouldn't force a full
   re-ingest; retry at the step level (the webhook bridge already does this).
4. **Templates** — ship starter pipelines ("S3 → Cognee", "ServiceNow → webhook").

---

## 10. TL;DR

- A **pipeline** = **trigger** + **source** (connector instance + `vault://` creds
  + capability) + one or more **sink steps** from [`sink.md`](./sink.md). The sink
  write happens **only when the pipeline runs**.
- The **canvas** wires `Trigger → Connector → Sink(s)`, reusing
  `POST /v1/secrets/material` and `POST /v1/connectors`, adding a **sink registry**
  (`/v1/sinks/types`) and a **pipeline** resource (`/v1/pipelines` + `:run`).
- The **page** gains a **Test tab** (REST shows the async poll + per-sink status;
  MCP shows synchronous `tools/call`), both with "Copy as CLI".

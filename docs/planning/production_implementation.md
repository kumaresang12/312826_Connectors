# Production Implementation Plan

**Purpose.** One plan that sequences the **three** initiatives we're committing to
production, shows how they interlock, and details the concrete lifecycle for a
**new tenant** who registers a connection against one of our connectors and then
**calls it durably at call time**.

**Version:** 2.5 · **Date:** 2026-07-20 · **Status:** In build — Milestone 0 + Milestone 1 + **Milestone 2 (A-P2 self-healing retry orchestrator)** + **Milestone 3 (A-P4 ingestion throughput + A-P5 partition fan-out)** complete; Workstream C complete (C-1a…C-1j). All three Foundation corpora register, **durable crash-and-resume was demonstrated live** on Temporal, a **real S3 backfill succeeded** (real creds, `AssumeRole`, content chunked into Enterprise Memory), runs surface on the **CF console Runs page linked to their connection**, each corpus **self-refreshes** via a Temporal Schedule (auto backfill-then-delta), a **background reconcile loop picks up new connections and re-paces schedules without a worker restart**, **transient run failures now self-heal** (`retry-orchestrator` re-enqueues `retryable_error` runs with capped exponential backoff off a durable side-store, same `run_id`, dead-lettering on exhaustion — **live-verified**), ingestion now runs **bounded-concurrency prepare + batched upsert** (throughput knobs proven outcome-invariant), and a multi-partition run **fans out one pinned child `RunRequest` per plan partition** (worker-coordinated, deterministic/idempotent, capped). **Next:** Workstream B/C breadth + optional path-to-world-class items (§9).

## Progress log

> Updated at the end of every milestone. Each entry records what shipped, whether
> we are **in sync** with this plan, and what remains.

### Milestone 0 — A-P0 (bulk guardrail + bounded buffer) + A-P3 (hard deadlines) ✅ COMPLETE

**Shipped (runtime-worker, backend-only — no UI change):**

- **A-P0 bulk guardrail** — new `RunRequest.bulk` flag (producer-pinned from capability
  metadata, mirrors `dry_run_supported`). The executor **refuses a bulk/streaming
  capability on the buffering `:execute` path** with a `TerminalError` → routed to DLQ.
  Dry-run of a bulk capability is still allowed (no execution, no buffering).
- **A-P0 bounded buffer** — the `:execute` path enforces a **record-count cap** and an
  **approximate byte cap** while accumulating; breach → `TerminalError` with a
  "route through the streaming ingestion path" message. This is the *producer-independent*
  OOM/oversize-message safety net (fires even if the producer never sets `bulk`).
  Tunable via `CF_WORKER_MAX_RESULT_RECORDS` (default 100k) and
  `CF_WORKER_MAX_RESULT_BYTES` (default 4 MiB).
- **A-P3 hard deadline** — `execute()` is bounded by the run deadline via
  `asyncio.timeout`. Elapsed-before-start or timeout mid-run → `RetryableError`
  (transient, re-runnable), not terminal.

**Files:** `runtime_worker/bus.py` (flag), `runtime_worker/executor.py` (guardrail +
caps + deadline, refactored into `_drive_execute`), `runtime_worker/settings.py` (cap
knobs), `runtime_worker/composition.py` (wire caps; tightened resolver typing),
`tests/test_hardening.py` (new suite: guardrail, both caps, deadline).

**Verification:** `pytest services/runtime-worker` → **103 passed, 1 skipped**; new
suite **8 passed**; `ruff` + `mypy --strict` clean on all edited files (executor's
pre-existing tolerated violations were *reduced*, not increased; import sort fixed).

**UI change:** none required. (Optional future polish: surface "deadline exceeded" and a
"streaming" capability badge in the console — deferred; real UI work lands in Workstream B.)

**In sync?** Yes. One deliberate scope note kept honest: the executor now *enforces*
`bulk`, but **pinning `bulk=True` at the producer** (control-plane `:execute`, derived from
`CapabilityMode.STREAM` / the `streaming` trait) is **not yet wired** — tracked into
**Milestone 1** alongside A-P1. The bounded-buffer caps already protect against OOM today
regardless of the producer, so the safety objective of Milestone 0 is met.

**Next:** Milestone 1 — A-P1 (Temporal-backed ingestion) + producer `bulk` pinning +
B-D1 (connection handles) + B-D2 (`cf-sidekick`).

### Milestone 1 — Slice 1a: B-D1 connection-handle surfacing + producer-pinning decision ✅

Milestone 1 is being delivered as **ordered, independently-committed slices** (it spans
ingestion, control-plane, northbound-mcp, and the console). This is slice 1a.

**Producer `bulk` pinning — decision (kept honest):** we traced the producer path and
found the `RunRequest` is built in `northbound-rest`'s `Dispatcher`, which has **no
capability metadata** (it only knows tenant/connector/version/config). The only place
with the plugin `spec()` is the runtime-worker. A spec-derived rule "`CapabilityMode.STREAM`
⇒ `bulk` ⇒ refuse on `:execute`" would **break the working postgres-cdc demo**, whose sole
`STREAM` capability (`stream_changes`) is deliberately run *bounded* (via `max_events`)
through `:execute`. There is no safe automatic "is this run unbounded?" signal at the
producer. **Decision:** keep `bulk` as an **explicit opt-in** (already enforced by the
executor since Milestone 0); the always-on record/byte caps remain the real OOM guard.
Genuine bulk-routing is **folded into A-P1**, where the streaming ingestion path becomes
the real home for unbounded pulls and the caller/ingestion workflow sets `bulk` explicitly.

**Shipped — B-D1 Connection Handles (surfacing):**

- **Control-plane** — new `control_plane_api/handles.py::to_handle()` derives a stable,
  opaque, tenant-scoped **Connection Handle** (`cxn_<base32(instance_id)>`, our "PCID")
  from the durable connection-instance id. `ConnectorInstanceOut` now exposes it as a
  `handle` `computed_field`, so **`GET /v1/connectors`** carries it — deterministic, so
  the MCP dispatcher (slice 1b) can resolve a handle by matching the API's value with no
  reverse index.
- **Console** — the Connections page shows a **Handle** column rendered as a
  copy-to-clipboard chip (`HandleCell`), and the free-text filter now matches on handle.
  The frontend `ConnectorInstanceSchema` gained a nullish `handle` field.

**Files:** `control_plane_api/handles.py` (new), `control_plane_api/schemas.py`
(`handle` computed field), `tests/test_handles.py` (new: determinism/opacity/stability +
schema exposure), `web-console/src/lib/api/schemas.ts` (`handle` field),
`web-console/src/routes/connections.tsx` (Handle column + `HandleCell` + filter).

**Verification:** `pytest test_handles.py test_lifecycle_router.py` → **15 passed**;
`ruff` + `mypy` clean on edited control-plane files (only the pre-existing tolerated
`ProblemDetail` F401 remains, unchanged from HEAD). Frontend `tsc`/eslint: no new errors
attributable to these edits (pre-existing stale-`routeTree.gen.ts` route-typing and
prettier-version-mismatch complaints on untouched lines only).

**UI change:** yes — the **Handle column** on Connections (the one UI-visible change in
Milestone 1). B-D2's `cf-sidekick` and A-P1 are backend.

**In sync?** Yes. Remaining in Milestone 1: **B-D1 slice 1b** (MCP dispatcher resolves a
`connection` handle argument → instance, tenant-checked, §2.4 selection rules), **B-D2**
(`cf-sidekick` discovery), then **A-P1** (Temporal ingestion — the big rock: stand up the
ingestion worker service + Temporal server) as its own focused effort last.

### Milestone 1 — Slice 1b: B-D1 handle resolution in the MCP dispatcher ✅

Makes handles **functional**: an agent passes a `connection` handle in the MCP tool
arguments and the dispatcher runs against *that* instance (Pinkfish-PCID parity).

**Shipped (`northbound-mcp` + control-plane, backend-only):**

- **`ControlPlaneBridgeDispatcher` selection rules (§2.3/§2.4):** extract the `connection`
  arg (handle **or** dev name-alias), resolve it against the tenant-scoped instance list
  (`GET /v1/connectors?package_name&tenant_id` — tenant binding enforced by the query, so
  a cross-tenant handle is indistinguishable from a nonexistent one → `ConnectionNotFound`,
  §5.1). The arg is **stripped** before `:execute` (it's routing metadata, not connector
  input). Absent + exactly one exposed connection → today's behaviour; absent + >1 exposed
  → `ConnectionHandleRequired` listing the valid handles.
- **Whitelist value now accepts a comma-list (§4.2):** new `CF_MCP_GITHUB_CONNECTIONS` /
  `CF_MCP_S3_CONNECTIONS` knobs expose multiple connections per connector; a single name
  stays fully backward-compatible.
- **Audit (§5.5):** the control-plane `mcp.tool.invoked` row now records the resolved
  `handle` alongside the connection name, so the console MCP → Invocations tab shows *which
  account* an agent used.

**Files:** `northbound_mcp/control_plane_dispatch.py` (`_select_instance` + `_list_instances`,
arg-strip), `northbound_mcp/settings.py` + `composition.py` (comma-list knobs),
`northbound_mcp/tests/test_control_plane_bridge.py` (5 new tests: handle select, name alias,
missing handle, multi-exposed → required, single-exposed compat),
`control_plane_api/routers/connectors.py` (`handle` in the MCP audit detail).

**Verification:** `pytest services/northbound-mcp` → **57 passed, 1 skipped**;
control-plane handle/lifecycle → **15 passed**. `ruff`/`mypy` clean on edited files (only
pre-existing tolerated violations remain — verified identical to HEAD).

**UI change:** none (the handle *column* shipped in slice 1a). **D3 remainder** (console
"Expose via MCP" toggle + per-tenant `enum` of handles in `tools/list`) is still pending.

**In sync?** Yes. Remaining in Milestone 1: **B-D2** (`cf-sidekick` discovery), then **A-P1**
(Temporal ingestion) as its own focused effort last.

### Milestone 1 — Slice 1c: B-D2 `cf-sidekick` discovery ✅

Our equivalent of Pinkfish's `pinkfish-sidekick`: an **embedded** (no-connection) discovery
surface so an agent goes from a plain-English task to the right `(tool, connection)` without
hard-coding tool names (docs/connectors/connector_discovery.md §3).

**Shipped (`northbound-mcp`, backend-only):**

- **New `sidekick.py`** with two meta-tools, always advertised in `tools/list`:
  - `cf-sidekick__capabilities_discover` — **v1 lexical ranking** (deterministic token
    overlap over tool name/connector/title/description; name > title > description weighting,
    normalised 0..1). Zero external deps, offline, tenant-scoped. Optionally enriches each
    match with the tenant's exposed **connection handles** + a call hint.
  - `cf-sidekick__capability_details` — full `inputSchema` per named tool plus
    `connection_required` (true when >1 connection is exposed, §2.4) and a `connection`
    property whose `enum` is the tenant's valid handles (§2.5).
- **Routing:** `tools/call` intercepts `cf-sidekick__*` **before** the connector
  catalog/scope/dispatch path — no connector, no connection, no scope gate (there is no
  connector to authorize); results are strictly tenant-scoped so tenant A never sees tenant
  B's tools or handles (§3.1).
- **Connection enrichment** is injected via an optional `ConnectionProvider`; a
  control-plane-backed provider (`build_connection_provider`) is wired in `__main__` when a
  control-plane URL is set, and reads handles from `GET /v1/connectors` (slice 1a).

**Files:** `northbound_mcp/sidekick.py` (new), `northbound_mcp/app.py` (advertise + route +
`connection_provider` plumbing), `northbound_mcp/composition.py` + `__main__.py`
(control-plane connection provider), `tests/test_sidekick.py` (new: 12 tests — ranking,
tenant scoping, limit, `connection_required`, enum injection, and end-to-end over `/mcp`),
plus `tests/test_mcp_app.py` + `tests/test_mcp_auth.py` updated (the two meta-tools are now
always in `tools/list`).

**Verification:** `pytest services/northbound-mcp` → **69 passed, 1 skipped**. Ruff/mypy on
edited files: only pre-existing tolerated violations remain (verified identical to HEAD;
`_handle_tools_call` gained one return, 9→10, for the sidekick short-circuit — same
already-exceeded `PLR0911`). No compose change: `cf-sidekick` is on by default for every
`northbound-mcp` instance.

**UI change:** none. It surfaces in the console MCP Tools tab as two extra tools; no bespoke
UI work needed.

**In sync?** Yes. **Workstream B (D1+D2) is now functionally complete** — Pinkfish parity:
discover → pick account by handle → call, on our governed, whitelist-first runtime. Remaining
in Milestone 1: **A-P1** (Temporal ingestion) as its own focused effort. Deferred polish:
**B-D3** (console "Expose via MCP" toggle + per-tenant handle `enum` in the connector
`tools/list`) and **B-D4** (optional embeddings discovery).

### Milestone 1 — Slice 2: A-P1 Temporal-backed ingestion ✅

The big rock: make a terabyte-scale corpus pull **survive worker death**. Temporal persists
the workflow, retries the activity, and the activity resumes from the **last heartbeated page
cursor** instead of restarting the corpus. This is the real home for genuine bulk pulls
(the `bulk` routing folded here in slice 1a).

**Shipped (`services/ingestion`, backend-only):**

- **Wire-free durable core — `ingestion/durable.py` (new).** `IngestRequest` /
  `IngestResult` (serializable pydantic — the workflow/activity boundary types),
  `IngestionRegistry` (worker-held map of `(connector, corpus) → Source factory + spec`;
  deliberately **not** serialized — it holds live `Source`/`memory`), and **`run_ingestion`**
  — the pure async driver both the Temporal activity **and** the in-process `Ingestor`
  fallback share. It honours a `resume_cursor` (crash-resume) and an `on_page` callback (the
  per-page heartbeat). Zero `temporalio` import here, so it runs and is unit-tested offline.
- **`workflow.py::_run` gained an optional `on_page(cursor)` hook** — invoked at every page
  boundary; best-effort (failures suppressed) so a heartbeat hiccup can never corrupt a pull.
- **Temporal adapter — `ingestion/temporal_worker.py` (new), behind the optional `temporal`
  extra.** A deterministic **workflow** (`CfIngestCorpusWorkflow`) that executes one
  **activity** (`cf_ingest_corpus`) with an unlimited-retry policy + a 2-min heartbeat timeout;
  the activity reads any prior heartbeat cursor for resume and passes `activity.heartbeat` as
  the per-page callback. Uses the deterministic `workflow_id` (`ingest.{tenant}.{connector}
  .{corpus}`) so a re-submit converges on the running workflow. Registry is bound to the
  worker (activity is a method), never serialized. Pydantic data converter for the DTOs.
- **Worker entrypoint — `ingestion/__main__.py` (new).** `python -m ingestion --check`
  validates the adapter loads (fails fast if the extra is missing — used by CI/compose);
  `python -m ingestion` runs a Temporal worker on the `cf-ingestion` task queue.
- **Compose — `temporal` dev server** (`temporalio/temporal` single-binary, SQLite + Web UI on
  8233) added under the **`temporal` profile** so a default `up` stays lean:
  `docker compose --profile temporal up -d temporal`.
- **`bulk` routing (slice 1a fold-in):** the streaming ingestion path *is* the bulk home — a
  memory-bounded, page-checkpointed pull — so unbounded volume goes here, not through the
  in-memory `:execute` buffer. The Milestone-0 record/byte caps remain the OOM guard on
  `:execute`; `bulk` stays an explicit opt-in there.

**Files:** `ingestion/durable.py` (new), `ingestion/temporal_worker.py` (new),
`ingestion/__main__.py` (new), `ingestion/workflow.py` (`on_page` hook), `ingestion/__init__.py`
(export durable core), `pyproject.toml` (`temporal` extra), `tests/test_durable.py` (new: 8
offline tests — backfill, per-page heartbeat, crash-resume, delta, registry, id determinism),
`tests/test_temporal_worker.py` (new: skips without the extra; asserts definitions load **and**
runs the workflow end-to-end on a Temporal time-skipping test server), `deploy/local/
docker-compose.yaml` (`temporal` service), `deploy/local/tests/test_compose_shape.py`
(`TestTemporalWiring`).

**Verification:** `pytest services/ingestion` → **22 passed** with the extra installed
(includes a **real workflow run** on the Temporal test server producing `documents_seen=2`,
`last_cursor="2"`); **18 passed, 1 skipped** without it (the CI/offline posture). `python -m
ingestion --check` → OK. Compose shape → **78 passed**. Ruff clean on all edited files; mypy
clean except the one pre-existing tolerated `cf_parse` untyped-import (identical to
`workflow.py` on HEAD).

**UI change:** none. Temporal ships its own Web UI on `:8233` for run inspection.

**In sync?** Yes. **Milestone 1 is complete** (Workstream B D1+D2 + A-P1). The durable
orchestration skeleton + fallback are in place and validated end-to-end. **Follow-up (Workstream
C):** register each connector's `Source` factory + `IngestionSpec` into the worker's
`IngestionRegistry` so real corpora (ServiceNow KB, SharePoint docs, S3 objects) ingest
durably — the worker currently boots with an empty registry. Deferred polish: **B-D3** / **B-D4**.

### Workstream C — Slice C-1a: connector → ingestion `Source` adapter ✅

Turns A-P1 from a skeleton into a real pipeline: a **generic adapter** that drives any
connector's document-producing capability through the *streaming* ingestion path (never the
buffering `:execute`), so a corpus flows connector → parse/chunk/DLP → Enterprise Memory under
the Temporal workflow's per-page cursor heartbeats.

**Shipped (`services/ingestion` + `connectors/servicenow`, backend-only):**

- **`ingestion/connector_source.py` (new).** `ConnectorCorpusSource` bridges the connector
  **9-method contract** to the ingestion `Source` protocol: builds a `RunContext`
  (secrets + checkpoint + far-future deadline), calls `plugin.plan(...)`, iterates
  `plugin.execute(...)` (the connector owns its own pagination), and **batches** the flat
  record stream into `Page`s sized by `page_size`, each carrying the max `cursor_field` value
  as `next_cursor`. Each raw record → `IngestedRecord` via the corpus `IngestionSpec`'s
  `body_field` / `cursor_field` / `acl_field` / `citation` names. `ConnectorSourceProvider` +
  `register_connector_corpus(...)` are the reusable wiring primitives (the live worker will
  loop over a plugin's `spec().ingestion`).
- **Delta (v1):** `since` is applied **adapter-side** (skip records `<= since`) — connector-
  agnostic and always correct; the `since` is also forwarded in the plan `input` so a
  connector that can push the filter server-side can do so later without an adapter change.
- **ACL:** no `acl_field` ⇒ tenant-public; with a field ⇒ a single namespaced principal
  (`{acl_field}:{value}`). Richer per-source normalisation (SharePoint SIDs, ServiceNow role
  sys_ids) is a later refinement.
- **ServiceNow declares its first corpus:** `ConnectorPackage.ingestion` now carries
  `kb_knowledge` (capability `sync_kb`, cursor `sys_updated_on`, HTML `text` body, ACL
  `kb_knowledge_base`, citation title `short_description`) — the reference document-ingestion
  corpus.
- **Protocol typing fix:** `Source.pages` is now declared `def … -> AsyncIterator[Page]`
  (async generators aren't coroutines) — this also *removes* the long-standing pre-existing
  mypy `__aiter__` error on the driver.

**Files:** `ingestion/connector_source.py` (new), `ingestion/source.py` (protocol typing),
`ingestion/pyproject.toml` (`cf-sdk` dep), `connectors/servicenow/.../connector.py`
(`ingestion` block), `tests/test_connector_source.py` (new: 8 tests — a **real ServiceNow
connector** driven through the adapter over a fake HTTP transport ingesting into Enterprise
Memory with ACL/citation, plus unit tests for batching, per-page cursor, delta filter, ACL
derivation, doc-id fallback, provider build).

**Verification:** `pytest services/ingestion` → **29 passed**; `pytest connectors/servicenow`
→ **36 passed**. Ruff clean on new/edited files; mypy clean on `connector_source.py`/`source.py`
(ServiceNow's `SIM102`/`PLR2004` and `workflow.py`'s `_parse_body` violations are pre-existing,
verified identical to HEAD).

**UI change:** none.

**In sync?** Yes. **Remaining for Workstream C to make it *live* (Slice C-1b):** wire the
worker `__main__` to (1) `PluginLoader.discover()` connectors, (2) fetch each exposed
connection instance's config + `vault://` refs from the control-plane, (3) build a Vault-backed
`SecretResolver`, and (4) `register_connector_corpus(...)` per `spec().ingestion` corpus — then
a real backfill shows up in the Temporal UI. Also pending: declare `IngestionSpec` on
SharePoint (documents) and S3 (objects); live E2E needs real credentials.

### Workstream C — Slice C-1b: live worker registry (control-plane → registry) ✅

The worker now boots with a **populated** registry instead of an empty one: it discovers
installed connectors, reads active connections from the control-plane, and registers a corpus
per connection — so the durable Temporal orchestration has real corpora to run.

**Shipped (`services/ingestion`, backend-only):**

- **`ingestion/bootstrap.py` (new).** Three steps: `discover_plugins()` (entry-point group
  `connector_framework.plugins`, skipping malformed wheels), `fetch_connections(base_url)`
  (`GET /v1/connectors?state=active`, splitting each instance's `config` into plain values +
  `vault://` refs via `partition_config`), and **`build_registry(...)`** which **groups all
  connections by `(connector, corpus)`** into ONE tenant-aware provider each (the registry key
  has no tenant), skipping connectors with no installed plugin or no declared `ingestion`
  corpora. Returns the `IngestionRegistry` + a list of `CorpusRegistration` diagnostics.
- **`ConnectorSourceProvider` is now tenant-aware.** It holds a `plugin_factory` (fresh plugin
  per `build`, so per-run state never leaks across tenants) and a **binding per tenant**
  (`bind(tenant=…, connection=…, config=…, secrets=…)`); `build(request)` selects the binding
  matching `request.tenant` and raises `CONNECTION_NOT_FOUND`-style `KeyError` for an
  unregistered tenant. This resolves the multi-tenant collision the `(connector, corpus)` key
  would otherwise cause.
- **`__main__` wired + `--list` diagnostic.** `python -m ingestion --list` prints the plugins,
  connections, and corpora that *would* be served — a **zero-Temporal** verification of the live
  wiring. `python -m ingestion` builds the same registry then runs the Temporal worker.
  `CF_CONTROL_PLANE_URL` selects the control-plane; a control-plane outage degrades gracefully
  (empty registry, logged) rather than crashing the boot.
- **Secret resolution stays injectable** (dev in-memory; prod injects a broker/Vault resolver —
  invoked lazily at execute time inside the activity). No secret is read at bootstrap.
- **`IngestionSpec` gained a self-describing `doc_id_field`** (default `id`); ServiceNow declares
  `sys_id`, so the adapter keys delta-upserts correctly without a per-caller override.

**Files:** `ingestion/bootstrap.py` (new), `ingestion/__main__.py` (`--list` + live registry),
`ingestion/connector_source.py` (tenant-aware provider), `ingestion/pyproject.toml` (`httpx`),
`libs/cf-core/.../ingestion.py` (`doc_id_field`), `connectors/servicenow/.../connector.py`
(`doc_id_field="sys_id"`), `tests/test_bootstrap.py` (new: 7 tests — `partition_config`,
`fetch_connections` over a fake httpx transport, `discover_plugins` skipping bad wheels,
`build_registry` grouping two tenants + skipping unknown connectors, and a **real ServiceNow
backfill driven through a bootstrap-built registry**), `tests/test_connector_source.py`
(tenant-aware provider test).

**Verification:** `pytest services/ingestion` → **36 passed**; `connectors/servicenow` → **36
passed**. Ruff + mypy clean on all new/edited files. **Live smoke:** against the running stack,
`python -m ingestion --list` discovered **6 plugins / 6 connections** and (after creating a
ServiceNow connection for tenant `dev`) **registered `servicenow/kb_knowledge` (capability
`sync_kb`, tenant `dev`)** — the demo connection was then removed, leaving the stack clean.

**UI change:** none (the worker is a backend process; Temporal's own UI on `:8233` shows runs).

**In sync?** Yes. A real corpus now registers into the live worker end-to-end. **Remaining for
Workstream C:** declare `IngestionSpec` on SharePoint (documents) + S3 (objects) so those
corpora register too; and a real backfill (needs live ServiceNow credentials) to populate
Enterprise Memory + appear in the Temporal UI. Deferred polish: **B-D3** / **B-D4**.

### Workstream C — Slice C-1c: ingestion worker as a compose service ✅

The worker is no longer a `python -m ingestion` you run by hand — it's a first-class,
profile-gated service in the local harness, so the durable ingestion backbone comes up with
the rest of the stack and its registry is populated from the live control-plane at boot.

**Shipped (`deploy/local`, infra-only):**

- **`ingestion-worker` service (new).** Builds from the shared `services.Dockerfile`
  (`SERVICE=ingestion`, `MODULE=ingestion`, `PORT=0` — no HTTP surface), overrides the image
  CMD to `python -m ingestion` (Temporal worker loop, not uvicorn), and is **gated behind the
  `temporal` profile** alongside the Temporal server. Env: `TEMPORAL_TARGET=temporal:7233`,
  `TEMPORAL_NAMESPACE=default`, `CF_CONTROL_PLANE_URL=http://control-plane-api:8080`. It
  `depends_on` **temporal** *and* **control-plane-api** being `service_healthy`, so the first
  boot registers corpora rather than starting empty (a CP outage still degrades gracefully at
  runtime). The inherited `--check` healthcheck exercises the Temporal-adapter import path.
- **`temporalio` promoted to the root `dev` extra.** The shared image builds with
  `uv sync --frozen --extra dev`, which (per the Dockerfile's own note) does *not* traverse
  workspace-member optional extras — so ingestion's `[temporal]` extra wouldn't reach the image.
  `temporalio>=1.8,<2` is now declared at the root (same rationale as `asyncpg`/`hvac`), and
  `uv.lock` regenerated, so both `python -m ingestion` and its `--check` have the dependency.
- **Compose-shape test extended.** `ingestion-worker` joins the `APP_SERVICES` / `APP_MODULES`
  / `APP_PORTS` tables and a new `TestIngestionWorkerWiring` asserts it is profile-gated, exposes
  no host port, runs `python -m ingestion`, gates on temporal + control-plane health, and carries
  the expected env.

**Files:** `deploy/local/docker-compose.yaml` (`ingestion-worker` service + refreshed `temporal`
comment), `pyproject.toml` (`temporalio` in `dev`), `uv.lock` (regenerated),
`deploy/local/tests/test_compose_shape.py` (tables + `TestIngestionWorkerWiring`).

**Verification:** `pytest deploy/local/tests/test_compose_shape.py` → **86 passed**;
`docker compose --profile temporal config` validates. **Live smoke** against the running stack:
`--build ingestion-worker` came up **healthy**, logged `worker connected to temporal:7233
(ns=default) queue=cf-ingestion; registered corpora=0` (no active ingestion connection yet).
Creating a ServiceNow connection for tenant `dev` (via `fixtures/servicenow/register.sh
CREATE_INSTANCE=1`) and restarting the worker flipped it to **`registered corpora=1`**
(`servicenow/kb_knowledge`); the demo connection was then deleted (`204`) and the worker
restarted back to a clean `registered corpora=0`.

**UI change:** none directly. Temporal's own Web UI on **`http://localhost:8233`** shows
ingestion workflows once a backfill is triggered (needs live credentials).

**In sync?** Yes. The durable ingestion worker now boots with the stack under the `temporal`
profile and populates its registry from the live control-plane.

### Workstream C — Slice C-1d: SharePoint + S3 corpora, and a durability demo ✅

All three **Foundation** corpora now declare an Enterprise Memory contract, and the durable
crash-and-resume behaviour was exercised end-to-end against the live Temporal server.

**Shipped:**

- **SharePoint `documents` corpus.** `sharepoint` declares `IngestionSpec(corpus="documents",
  capability="sync_documents", cursor_field="lastModifiedDateTime", doc_id_field="id",
  citation url=`webUrl`/title=`name`)`. The Graph delta page is metadata-first; per-item body
  download + permission ACLs are a flagged later enrichment.
- **S3 `objects` corpus.** `aws-s3` declares `IngestionSpec(corpus="objects",
  capability="sync_objects", cursor_field="last_modified", doc_id_field="key")`. Object *body*
  fetch (`get_object` + parse) is the later enrichment; listing metadata registers the corpus and
  drives the pipeline now.
- **Synthetic `demo/docs` corpus + a trigger CLI (dev-only).** `ingestion/demo.py` is a
  credential-free `Source` (N docs across pages, sleeping per page) so the durable path can be run
  and *watched* without live creds. `python -m ingestion --trigger …` starts (and awaits) one
  workflow; `CF_INGEST_DEMO=1` registers the demo corpus. It never registers in a default worker
  (env flag unset in prod).
- **Per-run `heartbeat_timeout_seconds` on `IngestRequest`** (default 120s) so a crash-resume demo
  detects a dead worker fast without touching the safe default.
- **Compose knob** (`CF_INGEST_DEMO`/`_DOCS`/`_PAGE_SIZE`/`_DELAY_S`, off by default) on the
  `ingestion-worker` service, tunable at `up` time via `${VAR}` interpolation.

**Files:** `connectors/sharepoint/.../connector.py`, `connectors/s3/.../connector.py`,
`services/ingestion/src/ingestion/demo.py` (new), `.../__main__.py` (`--trigger`, demo wiring),
`.../durable.py` (`heartbeat_timeout_seconds`), `.../temporal_worker.py`
(`DEFAULT_HEARTBEAT_TIMEOUT_SECONDS` + per-run override), `deploy/local/docker-compose.yaml`
(demo knobs), `services/ingestion/tests/test_demo.py` (new: 3 tests).

**Verification:** `pytest services/ingestion` + compose-shape → **125 passed**; ruff clean on new
files. **Live registration:** with the running stack, `--list` registered **3 corpora** —
`aws-s3/objects` (from the real `aws-s3-demo` connection), `sharepoint/documents` (from a demo
connection), and `demo/docs`.

**Durability demo (live, against the compose Temporal):** a 1 000-doc backfill on `demo/docs`
was triggered (`ingest.dev.demo.docs.crash2`), then the worker was **`docker kill`-ed
(SIGKILL) mid-run**. Evidence:
- mid-run `describe` → activity **Attempt 1**, `LastHeartbeatDetails ["000079"]` (cursor
  advancing per page);
- after the kill → worker `Exited (137)`, yet the workflow stayed alive on **Attempt 2, State
  Scheduled, `LastHeartbeatDetails ["000679"]`** (Temporal detected the dead worker via the 15 s
  heartbeat timeout and rescheduled the activity, **preserving the cursor**);
- after `docker start` (a fresh worker, empty in-memory store) → the *same* workflow **completed**
  with `documents_seen=320` (docs 680–999) and `last_cursor=000999` — i.e. it **resumed from
  000679 rather than restarting from 0**. History: one `WorkflowExecutionStarted` +
  `ActivityTaskScheduled` (07:37:40) → `ActivityTaskStarted` at 07:41:54 (the post-crash retry) →
  `ActivityTaskCompleted` → `WorkflowExecutionCompleted`; total `RunTime 5m51s` spanning the crash.

**UI:** the durable run is visible in **Temporal's Web UI on `http://localhost:8233`** (part of
this stack) — the workflow, its activity attempts, heartbeat cursor, and result. As of slice
**C-1e** (below) the run is **also** visible in the framework's own web console Runs page.

**In sync?** Yes. **Remaining for Workstream C:** a real backfill on live ServiceNow/SharePoint/S3
credentials (populates Enterprise Memory with real content). Body-extraction enrichment for
S3/SharePoint and deferred polish **B-D3** / **B-D4** remain.

### Workstream C — Slice C-1e: durable ingestion runs on the CF console Runs page ✅

The ingestion worker owns its orchestration on Temporal, so its runs never flow through the
control-plane `:execute` path and were previously visible **only** in Temporal's UI — not in the
framework's own console. This slice bridges the two run lanes into **one pane**: the console Runs
page now shows connector-capability runs **and** durable ingestion backfills side by side.

**Shipped:**

- **Control-plane `POST /v1/runs` (upsert) + `PATCH /v1/runs/{id}` (finalize).** A plane that owns
  its own orchestration can now record a run on the same store the console reads. `POST` upserts by
  a caller-supplied id, so a crash-and-resume backfill (activity re-run under the *same* Temporal
  workflow id) stays **one row** that transitions `running → succeeded`, rather than a row per
  attempt. `PATCH` finalizes with a result summary and stamps `finished_at` on terminal status.
  `attempts` is `StrictInt` (a fuzzed boolean is a 422, not a silent coerce), and both routes
  document the `400` malformed-body branch — the generic OpenAPI contract fuzzer passes.
- **`ingestion.run_reporter.RunReporter`.** The Temporal activity calls `start()` at the top of each
  attempt (upsert `running`, `attempts=info.attempt`) and `finish()` on completion
  (`succeeded`/`failed` + a `documents_seen`/`chunks_upserted`/`last_cursor`/`data_class_counts`
  summary). The run id is a deterministic `uuid5` of the workflow id. Reporting is **best-effort**:
  every call swallows + logs transport errors, so an unreachable/slow console can never stall or
  fail a durable ingest (durability is Temporal's job, not the console's). It is the *only* module
  in the durable path that imports `httpx`; `ingestion.durable` stays dependency-light and
  `temporal_worker` keeps the reporter behind a `TYPE_CHECKING` import so the workflow module stays
  wire-free.
- **Console reads it as-is.** An ingestion run carries `capability=ingest:{corpus}`; the Runs page
  renders the `running` status chip, the Connection, and the result summary on the detail page —
  **no frontend change required**.
- **Run links to its real connection (fix).** The run's `instance_id` is the **control-plane
  connection id** (UUID) the worker actually used — resolved from the registry binding for the run's
  tenant (`ConnectorSourceProvider.connection_for`) and threaded through the activity into
  `RunReporter.start`. The Runs page keys connections by that id, so an ingestion run now resolves to
  the same **connection card** (bold display name) as the connector's `:execute` runs instead of
  showing a bare connector name. To carry the id, `bootstrap.ConnectionInfo` now captures `id` from
  `GET /v1/connectors` and binds it alongside the connection name. It falls back to the connector
  name only when no connection id is known (the credential-free demo corpus). Verified live: a fresh
  `aws-s3/objects` backfill reports `instance_id=<aws-s3-demo UUID>` and renders under **aws-s3-demo**.

**Files:** `services/control-plane-api/.../schemas.py` (`RunCreateIn`/`RunPatchIn`),
`.../routers/runs.py` (`POST`/`PATCH`), `services/ingestion/.../run_reporter.py` (new),
`.../temporal_worker.py` (reporter wired into the activity + `build_worker`), `.../__main__.py`
(`_serve` builds the reporter), plus tests
(`test_phase_b_console.py` +3, `test_run_reporter.py` new: 4).

**Verification:** `pytest services/ingestion services/control-plane-api` → **479 passed**
(incl. the OpenAPI contract fuzz on the new routes); ruff clean on new files. **Live:** rebuilt
`control-plane-api` + `ingestion-worker`, triggered a 200-doc `demo/docs` backfill, and the run
appeared in `GET /v1/runs?tenant_id=dev` as `ingest:docs` / `inst=demo` / **succeeded** with detail
`records=[{documents_seen:200, last_cursor:"000199", data_class_counts:{internal:200}}]` — i.e. the
same durable run Temporal orchestrates now shows on the CF console.

### Workstream C — Slice C-1f: Vault-backed secret resolution for the ingestion worker ✅ (real run needs creds)

The demo above used a **credential-free synthetic corpus**. A *real* backfill needs the connector's
live credentials, which are stored as `vault://` refs on the connection (e.g. S3's `access_key_id` /
`secret_access_key` / `external_id`). The ingestion worker's bootstrap previously defaulted to an
**in-memory** resolver that resolves nothing — so this slice wires real Vault reads.

**Shipped:**

- **`ingestion.vault_secrets.VaultSecretResolver`** — a KV v2 reader (async wrapper over `hvac`,
  per-ref in-process cache) using the platform-wide URI convention
  `vault://<mount>/data/tenants/{tenant}/connectors/{connector}/{connection}#field`. Mirrors
  `runtime_worker.secrets.VaultSecretResolver` (a future consolidation into a shared `cf-sdk[vault]`
  is noted in-module).
- **`resolver_from_env()`** — builds the resolver from `CF_INGEST_VAULT_ADDR` / `CF_INGEST_VAULT_TOKEN`,
  returns `None` (→ in-memory fallback) when unset or `hvac` is absent, and refuses an
  address-without-token (no unauthenticated client). Wired into `bootstrap.build_registry` via
  `_load_registry`; the worker now logs `secret resolver = vault`.
- **Compose** — `ingestion-worker` gains `CF_INGEST_VAULT_ADDR`/`_TOKEN` (dev Vault + root token,
  same as the runtime worker) and a `vault: service_healthy` dependency. Demo knobs default **off**.

**Files:** `services/ingestion/.../vault_secrets.py` (new), `.../__main__.py` (`_load_registry`
resolver wiring), `deploy/local/docker-compose.yaml` (Vault env + dep + comment),
`services/ingestion/tests/test_vault_secrets.py` (new: 8 tests).

**Verification:** `pytest services/ingestion services/control-plane-api` → **487 passed**; ruff clean.
**Live:** rebuilt + recreated `ingestion-worker` with the **demo corpus OFF** — it registers exactly
**1** corpus (`aws-s3/objects` from the real `aws-s3-demo` connection) and reports `secret resolver =
vault`.

**Real backfill (live, real creds).** After seeding the S3 base creds + `external_id` into the dev
Vault at `secret/tenants/dev/connectors/aws-s3/aws-s3-demo`, a real `aws-s3/objects` backfill
**succeeded**: the worker resolved the `vault://` refs, performed `sts:AssumeRole`
(`arn:…:role/platform-s3-readonly` + external id) and listed the bucket — the run shows on the CF
console as `ingest:objects` / `inst=aws-s3` / **succeeded**, attempts 1, with a real
`last_cursor="2026-07-16T07:35:24+00:00"` (the `LastModified` of the one object under `ingest/`,
`test.txt`). No dummy involved.

**Object-body enrichment (now wired).** The first real run reported `documents_seen=0` because
`sync_objects` paged **metadata only** (no `body` to chunk) while the cursor still advanced — a real
timestamp beside a zero doc count. That gap is now closed: the ingestion adapter passes a generic
`include_body` signal on the plan, and S3's listing lane hydrates each object inline
(`get_object` + UTF-8 decode, size-capped) so the pipeline parses/chunks real content. A plain
`sync_objects`/`list_objects` call is unaffected (still metadata-only, no per-object GET). Re-running
the real backfill now reports **`documents_seen=1, chunks_upserted=1, data_class_counts={internal:1}`**
— the one object under `ingest/` (`test.txt`) is fetched, chunked and upserted into Enterprise Memory,
and the run shows **succeeded** on the console with that record summary. Connectors whose sync
capability already returns bodies (GitHub, ServiceNow) ignore the flag. *(C-1j makes the decode
content-type-aware: text/html/markdown are parsed per object; binary objects are flagged and skipped,
not decoded as garbage.)*

*(Note: the dev Vault runs in **dev mode**, which is in-memory by design — it cannot persist to disk
without abandoning dev mode for a full server config (unseal keys + secret re-seeding). Since this only
affects local-dev convenience (production uses a real Vault/broker), it is intentionally left as-is;
re-seed with `deploy/local/fixtures/s3/register.sh` after a Vault restart.)*

### Workstream C — Slice C-1h: ingestion runs link to their connection ✅

An ingestion run was reporting `instance_id={connector}` (a bare `aws-s3`), so the console's Runs page
— which keys the Connection column by the connection **id** — couldn't resolve it and showed grey
text, unlike the connector's `:execute` runs. Fixed: the worker now reports the **control-plane
connection id (UUID)** the run actually used. `bootstrap.ConnectionInfo` captures `id` from
`GET /v1/connectors`; the binding carries it; `ConnectorSourceProvider.connection_for(tenant)` exposes
it; the Temporal activity threads it into `RunReporter.start` as `instance_id`. It falls back to the
connector name only when there is no connection (the credential-free demo). Verified: a fresh backfill
reports `instance_id=<aws-s3-demo UUID>` and renders under the **aws-s3-demo** connection card.

### Workstream C — Slice C-1i: Temporal Schedules for auto-ingestion ("connect once, stays fresh") ✅

Ingestion was Temporal-durable but **manually triggered**. This slice makes each corpus refresh itself.

**Shipped:**

- **`auto` ingestion mode** (`IngestRequest.mode`). A pure `ingestion.durable.resolve_auto()` lowers it
  to a concrete run: **no prior cursor ⇒ full backfill; a prior cursor ⇒ delta** resuming from it. So a
  single schedule always submits `auto` and gets "full load first, incremental thereafter" for free.
- **Cursor sourcing without new storage.** `RunReporter.latest_cursor(tenant, instance_id, corpus)`
  reads the newest *succeeded* `ingest:{corpus}` run's `last_cursor` from the existing run store. The
  Temporal activity resolves `auto` with it *before* reporting/running (a mid-run crash still resumes
  via the heartbeat cursor). Best-effort: any lookup error ⇒ backfill (idempotent, so only a re-scan).
- **`ingestion.scheduler.reconcile_schedules()`** — idempotent, **create-if-absent** reconciler run at
  worker boot. One Temporal Schedule per `(tenant, connector, corpus)` (id `cf-ingest-{tenant}-{connector}-{corpus}`),
  interval-based, `OVERLAP_SKIP`, small catch-up window. A newly created schedule fires
  `trigger_immediately=True` — that first fire *is* the auto-backfill on discovery. Existing schedules
  are left untouched (never a double backfill). Best-effort: a scheduling failure never stops the worker.
- **Wiring + knobs.** `_serve` calls the reconciler after connecting (demo connector excluded).
  `CF_INGEST_SCHEDULE_ENABLED` (default `true`) and `CF_INGEST_SCHEDULE_INTERVAL_S` (default `900`)
  added to the compose service. `CorpusRegistration` now carries `connector_version` so the schedule
  can build the request.

**Files:** `services/ingestion/.../durable.py` (`auto` mode + `resolve_auto`),
`.../run_reporter.py` (`latest_cursor`), `.../temporal_worker.py` (`_resolve_mode`),
`.../scheduler.py` (new), `.../bootstrap.py` (`connector_version` on registration),
`.../__main__.py` (`_maybe_reconcile_schedules` + `auto` in `--trigger`),
`deploy/local/docker-compose.yaml` (schedule env), tests
(`test_durable.py` +2, `test_run_reporter.py` +3, `test_scheduler.py` new: 4).

**Verification:** `pytest services/ingestion` → **61 passed**; ruff clean.
**Live:** on worker boot the log shows `reconciled 1 auto-ingest schedule(s) … 1 newly created +
backfilled` and `created schedule cf-ingest-dev-aws-s3-objects`. The immediate run auto-resolved to
`mode=delta since=2026-07-16T07:35:24+00:00` (a prior backfill's cursor exists → delta, 0 new docs),
and with a 120s test interval the schedule **fired 3× on its own** (`num_actions=3`, `next_action`
scheduled) — periodic deltas confirmed. Reset to the 900s default afterwards.

**Follow-ups (now closed in C-1j below):** the create-if-absent reconciler ran only at boot, so a
connection created later needed a worker restart and an interval change was never applied to an
existing schedule. C-1j adds a periodic reconcile loop + spec-diff schedule updates.

### Workstream C — Slice C-1j: reconcile loop, schedule re-pace & content-type-aware bodies ✅

Closes the three gaps left open by C-1i (and the S3 body-decode caveat from C-1g).

**Shipped:**

- **Gap #1 — new connections without a restart.** `build_registry()` now accepts an existing
  `registry` and **refreshes it in place** (re-`register`s each corpus; providers hold no cursor
  state, so overwriting is safe and in-flight runs are untouched). A background **reconcile loop**
  (`__main__._reconcile_loop`) re-reads the control-plane every `CF_INGEST_RECONCILE_INTERVAL_S`
  (default 60s), refreshes the live registry the worker's activities resolve against, and reconciles
  schedules — so a connection created *after* boot becomes ingestible and gets its schedule +
  immediate backfill with **no worker restart**. Runs concurrently with the worker; best-effort per
  tick (a control-plane blip is logged and retried next tick). Off switch: `CF_INGEST_RECONCILE_ENABLED`.
- **Gap #2 — interval changes applied.** `reconcile_schedules(..., update_existing=True)` now compares
  the desired interval to the live schedule and, on drift, calls `ScheduleHandle.update()` to **re-pace
  in place** (preserving a manual pause) instead of leaving the old cadence. Matching interval ⇒ no-op
  (no needless update, still no double backfill). `ScheduleReconcileResult.updated` surfaces the count.
- **Gap #3 — content-type-aware S3 bodies.** New `ingestion.mime.normalize_body_mime()` maps each
  object's transport `content_type` → a parser MIME (html / markdown / plain) or flags it
  `BINARY_MIME`. `IngestionSpec.mime_field` (set to `content_type` on S3's `objects` corpus) tells the
  adapter to resolve the **per-record** MIME instead of the static `body_mime`. The workflow now
  **recognises-and-skips** a binary/unsupported record (`documents_skipped`, 0 chunks, no error, cursor
  still advances) rather than feeding the parser garbage or failing the run. S3's `_hydrate_body` no
  longer UTF-8-decodes a clearly-binary payload (leaves the body empty; `content_type` alone flags it).

**Files:** `services/ingestion/.../bootstrap.py` (`registry=` refresh),
`.../scheduler.py` (`update_existing` + `_maybe_update` + `_desired_schedule`),
`.../__main__.py` (`_reconcile_loop` + `_spawn_reconcile_loop`),
`.../mime.py` (new), `.../connector_source.py` (`_body_mime_for`), `.../workflow.py` +
`.../durable.py` (`documents_skipped` + binary skip), `libs/cf-core/.../ingestion.py`
(`mime_field`), `connectors/s3/.../connector.py` (`mime_field` + binary-aware hydrate),
`deploy/local/docker-compose.yaml` (reconcile env), tests
(`test_mime.py` new, `test_scheduler.py` +3, `test_bootstrap.py` +1, `test_connector_source.py` +1,
`test_workflow.py` +1, `connectors/s3 test_connector.py` +1/updated).

**Verification:** `pytest services/ingestion` → **86 passed**; `pytest connectors/s3` → **48 passed**;
ruff clean.
**Live:** worker rebuilt/recreated with a changed schedule interval → boot log shows
`updated schedule cf-ingest-dev-aws-s3-objects to every 300s` and `1 re-paced`; the next pass reports
`0 re-paced` (idempotent); the loop logs `periodic reconcile every 60s` and `reconcile tick — 6
connection(s), 1 corpus/corpora live`.

**Remaining (optional):** pickup is still *poll-based* (≤ one reconcile interval), not an instant
control-plane→worker event; a push signal (webhook / Temporal signal) would make it immediate but adds
cross-service coupling — deferred as not worth it for the current cadence. Richer binary handling (PDF /
docx text extraction) is a parser-side extension, not an ingestion gap.

### Milestone 2 — Slice A-P2: self-healing retry orchestrator ✅

Closes the **transient-failure hole** in the runtime execution path. Before this, the worker
classified an outcome as `ok` / `retryable_error` / `terminal_error` and published accordingly —
`ok`/`retryable_error` → `cf.results.*`, `terminal_error` → `cf.dlq.*` — but **nothing acted on a
`retryable_error`**. A rate-limit or brief target outage was one-shot: the console marked the run
*failed* and it was never retried; only *terminal* errors reached the DLQ (and `dlq-replay` is a
manual operator tool). `RunRequest.attempt` was already on the wire but no service closed the loop.

**Shipped (new `retry-orchestrator` service — background loop, no HTTP surface, same shape as
runtime-worker):**

- **Remembers dispatches.** Consumes `cf.runs.{connector}` on its **own** consumer group
  (`cf-retry-orchestrator-runs`) and persists each `RunRequest` in a durable side-store keyed by
  `run_id`. The result envelope does not carry the request, so this cache is how a retry is
  reconstructed (this was the design fork we picked: **side-store over fattening every result
  message**).
- **Reacts to results.** Consumes `cf.results.{connector}` (`cf-retry-orchestrator-results`):
  `ok`/`terminal_error` → evict; `retryable_error` → a **pure decision core** (`decide_retry`,
  reusing `cf_sdk.retry.RetryPolicy` full-jitter capped exponential backoff) either **schedules a
  re-enqueue** (attempt < cap) or **dead-letters** (cap reached) onto `cf.dlq.*` in the exact
  envelope `dlq-replay` already understands.
- **Drains due retries.** A poll loop claims rows whose backoff has elapsed and re-publishes them to
  `cf.runs.{connector}` with **same `run_id`, `attempt`+1** (so the console's existing run record is
  updated in place, not forked). The schedule lives in **Postgres, not an in-memory `asyncio.sleep`**,
  so a pending retry survives an orchestrator/stack restart. An orphan sweep (TTL) reclaims dispatched
  rows whose result never came back (e.g. the worker terminal-DLQ'd directly).

**Files:** `services/retry-orchestrator/` (new): `core.py` (pure `decide_retry`), `store.py`
(`RetryStore` Protocol + in-memory), `db/{models,session,store}.py` + `alembic/` (durable
`retry_runs` table), `orchestrator.py` (`RetryOrchestrator` + `Publisher`), `kafka.py`
(consumer loops + publisher, reusing runtime-worker's wire encoders), `composition.py`, `__main__.py`
(`--check` + 3-task loop), `settings.py` (`CF_RETRY_*`), tests (`test_core.py`, `test_orchestrator.py`,
`test_sql_store.py`, `test_settings.py`). Root `pyproject.toml` (workspace member + PLC0415 ignores),
`deploy/local/docker-compose.yaml` (`retry-orchestrator` + `-migrate`), `deploy/local/tests/
test_compose_shape.py` (registration + wiring class).

**Verification:** `pytest services/retry-orchestrator` → **29 passed**; `ruff` + `mypy --strict` clean;
compose shape → **94 passed**.
**Live:** built + booted in the local stack (healthy; both consumer groups joined all six connectors'
`cf.runs.*`/`cf.results.*`). Injected a `retryable_error` result → log
`scheduled retry attempt=2 in 0.35s` then `re-enqueued run … attempt=2` onto `cf.runs.github`.
Injected a result already at the cap → `exhausted retries (max_attempts_exhausted (5/5)) —
dead-lettering` and the envelope landed on `cf.dlq.github`; the side-store row was then evicted.

**UI change:** none. Retries reuse the same `run_id`, so the existing console Runs page shows the
attempt climb in place; no new page needed.

**In sync?** Yes. Milestone 2 (A-P2) is complete. **Retry re-enqueue publishes straight to
`cf.runs.*`** (same path `dlq-replay` uses), deliberately **bypassing the scheduler's token-bucket**
for the first cut — the backoff itself paces retries; routing retries back through the rate limiter is
a noted future refinement, not a correctness gap.

**Next:** Milestone 3 — A-P4 (ingestion throughput: bounded-concurrency fan-out + batched
embed/upsert) and A-P5 (partition fan-out: one `RunRequest` per plan partition).

### Milestone 3 — Slice A-P4: ingestion throughput (bounded-concurrency fan-out + batched embed/upsert) ✅

Closes the **serial-ingest throughput hole**. The Temporal ingestion workflow streamed each page but
then processed records **strictly one at a time** — parse → chunk → classify → DLP → *await* a
per-document `upsert_chunks` — so the embed/upsert I/O for record *N+1* could not start until *N* had
been written. On terabyte corpora that round-trip-per-document is the dominant cost.

**Shipped (ingestion service — backend-only, no UI change):**

- **Pure prepare step.** `_process_record` was split into a **pure, I/O-free** `_prepare_record`
  (parse/chunk/classify/DLP → a `_RecordResult` value) and a separate write step. Purity is what makes
  concurrency safe: preparing records in any order cannot change the outcome.
- **Bounded-concurrency fan-out.** `_prepare_page` runs `_prepare_record` across a page under an
  `asyncio.Semaphore(max_concurrency)`; `_flush_upserts` groups the prepared `DocumentUpsert`s into
  `upsert_batch_size` batches and writes them through the **new `EnterpriseMemoryPort.upsert_batch`**,
  also bounded by the same semaphore. `_merge_page` folds the per-record results back **in page order**,
  so counters, `last_cursor`, refusal-reason order, and the stored chunk set are **byte-identical to the
  old strictly-sequential path**.
- **Outcome invariance is the load-bearing invariant.** The knobs may reorder *when* work happens, never
  *what* the result is. Cursor checkpoints still advance per page (memory-bounded, resume-safe).
- **Tunable, safe defaults.** `IngestTuning(max_concurrency, upsert_batch_size)` (both validated `> 0`),
  read from `CF_INGEST_MAX_CONCURRENCY` (default 8) and `CF_INGEST_UPSERT_BATCH_SIZE` (default 32),
  threaded through `run_ingestion` → `build_worker` → activity. `max_concurrency=1, upsert_batch_size=1`
  reproduces the exact legacy path.

**Files:** `ingestion/memory.py` (`DocumentUpsert` + `upsert_batch` on port & in-memory impl, refactored
`_apply`), `ingestion/workflow.py` (`IngestTuning`, `_RecordResult`, `_prepare_record`/`_prepare_page`/
`_flush_upserts`/`_merge_page`, tuned `_run`), `ingestion/durable.py` + `temporal_worker.py` + `__main__.py`
(thread tuning + env), `ingestion/__init__.py` (exports), `deploy/local/docker-compose.yaml` (knobs on
`ingestion-worker`), `tests/test_throughput.py` (new: invariance across knob matrix, identical stored
chunks, batching shape, bounded in-flight, knob validation).

**Verification:** `pytest services/ingestion` → **95 passed**; new throughput suite proves the outcome is
invariant to `(max_concurrency, upsert_batch_size)`, that batching actually groups documents, and that
in-flight upserts never exceed the cap; `ruff` clean, no new `mypy` findings.

### Milestone 3 — Slice A-P5: partition fan-out ✅

Parallelises a single logical run **across its plan partitions**. Originally scoped as "scheduler emits
one `RunRequest` per partition", but `plan()` (which *defines* the partitions) runs **inside the worker**,
so the scheduler cannot know them. We therefore implemented a **worker-side coordinator fan-out**: the
partitions are discovered where they live, then farmed back onto the runs stream as independent runs.

**Shipped (runtime-worker — backend-only, no UI change):**

- **Two new `RunRequest` fields.** `partition_key` (pins a run to one `PlanPartition.key`) and
  `parent_run_id` (links a child back to its coordinator).
- **Coordinator vs. child in the executor.** After `plan()`:
  - **No `partition_key`, >1 partition, dispatcher wired** → the run is a **coordinator**: it does *not*
    execute; it derives one **pinned child `RunRequest` per partition** (deterministic child `run_id` /
    `idempotency_key` from parent id + partition key, hashed when length-bound) and emits them via the
    `ChildDispatcher`, returning an `ok` fan-out summary.
  - **`partition_key` set** → the run **re-plans, filters the plan to that one partition, and executes
    only that slice**. Children never re-fan (loop guard); an unknown `partition_key` is terminal.
  - **Single-partition plan, or no dispatcher** → runs the whole plan in one execute (**unchanged
    behaviour** — backward compatible).
- **Deterministic ⇒ idempotent.** A coordinator retry re-emits the **same** child ids, so a duplicated
  fan-out collapses on the existing idempotency path. **Dry runs never fan out** (report planned partition
  count instead), and fan-out is capped by `DEFAULT_MAX_FAN_OUT` (breach → terminal, nothing emitted).
- **Dispatch path, both backends.** New `ChildDispatcher` protocol: `InMemoryBus` *is* its own dispatcher
  (children loop back into the same queue) and `KafkaRunDispatcher` publishes children to `cf.runs.*`
  (same topic/encoder the scheduler and `dlq-replay` use). Wired through `composition.py`; `__main__.py`
  closes the dispatcher on shutdown when it isn't the sink.

**Files:** `runtime_worker/bus.py` (`partition_key`/`parent_run_id`, `ChildDispatcher`, in-memory impl),
`runtime_worker/executor.py` (`_should_fan_out`/`_pin_partition`/`_derive_child_id`/`_child_request`,
coordinator/child branches, cap), `runtime_worker/kafka.py` (`KafkaRunDispatcher`), `composition.py` +
`__main__.py` + `__init__.py` (wiring/lifecycle/exports), `tests/test_partition_fan_out.py` (new: coordinator
fan-out, pinned-child slice, single-partition no-op, no-dispatcher passthrough, cap, idempotent retry,
dry-run, and an end-to-end loop-back through `Worker` + `InMemoryBus`).

**Verification:** `pytest services/runtime-worker` → **112 passed, 1 skipped**; new fan-out suite **9 passed**
(incl. end-to-end where a coordinator + both children each land a result); `ruff` clean and `mypy` clean on
edited files (executor's pre-existing tolerated `PLC0415` count was *reduced*, not increased).

**In sync?** Yes. Milestone 3 (A-P4 + A-P5) is complete. One deliberate deviation from the original wording:
partition fan-out is **worker-coordinated**, not scheduler-emitted, because partitions are only known after
`plan()` runs in the worker.

**Next:** Milestones 2–3 hardening complete; remaining backlog is Workstream B/C breadth (more connectors)
and the optional "path to world-class" items (§9).

## Source docs (the three workstreams)

| # | Workstream | Source doc | What it delivers |
|---|---|---|---|
| **A** | Resilience & fault tolerance | [`docs/planning/prioritized_hardening_plan.md`](./prioritized_hardening_plan.md) | The runtime survives terabyte-scale bulk without data loss (streaming sink, Temporal durability, retry orchestration, deadlines). |
| **B** | "Pinkfish-like" connection discovery + handles | [`docs/connectors/connector_discovery.md`](../connectors/connector_discovery.md) | Connection Handles (`cxn_…`, our PCID) + `cf-sidekick` discovery so agents pick *which account* and *which tool* at call time. |
| **C** | Integration landscape rollout | [`docs/connectors/integration-landscape.md`](../connectors/integration-landscape.md) | ~40 systems across 13 domains onboarded as governed connectors in waves (Foundation → W1 → W2 → W3). |

> **Companion references:** `docs/architecture/mcp-tool-plane.md` (MCP invariants), `docs/architecture/security-model.md`
> (tenant isolation, Vault brokerage), `docs/planning/top_priority.md` (current connector set),
> `docs/connectors-requirement/connector_build_requirements.md` (9-method contract).

---

## 1. How the three fit together

They are **layers**, not independent tracks:

```
        ┌─────────────────────────────────────────────────────────┐
  C     │  Integration Landscape: ~40 connectors (ServiceNow, SAP, │
(breadth)│  DB fleets, Genesys, Knowledge, AWS, …) — the WORKLOAD   │
        └───────────────────────────┬─────────────────────────────┘
                                     │ runs on
        ┌───────────────────────────┴─────────────────────────────┐
  B     │  Discovery + Connection Handles — the ACCESS/UX layer:    │
(access) │  register once, expose, discover, pick account by handle │
        └───────────────────────────┬─────────────────────────────┘
                                     │ executes through
        ┌───────────────────────────┴─────────────────────────────┐
  A     │  Resilient runtime — the FOUNDATION: streaming sink,      │
(founda- │  Temporal-durable ingestion, retry orchestration,        │
 tion)   │  enforced deadlines, checkpoints, DLQ, at-least-once      │
        └───────────────────────────────────────────────────────────┘
```

- **A is load-bearing.** Every connector in C, whether called as a bounded tool
  (path B) or a bulk ingest, flows through the same runtime. If A isn't hardened,
  every connector inherits the TB-scale failure modes and we retrofit ~40 later.
- **B is the front door.** It's how a tenant's registered connection becomes
  selectable at call time and how agents find it. It's small, mostly additive, and
  can proceed in parallel once A's call path is stable.
- **C is breadth.** It multiplies the value of A and B — but only safely *after*
  the load-bearing slice of A lands.

**Build order (summary):** `A(P0,P3,P1) → then interleave B(D1,D2) + C(Foundation/W1) → A(P2,P4,P5) + B(D3,D4) + C(W2,W3)`.

---

## 2. Workstream A — Resilience hardening

Full detail in [`prioritized_hardening_plan.md`](./prioritized_hardening_plan.md). Condensed here with build phases.

| Phase | Item | Change | Primary targets |
|---|---|---|---|
| **A-P0** | Bulk guardrail + **streaming sink** | Refuse bulk capabilities on the buffering `:execute` path; add an incremental sink so records stream to object store / Enterprise Memory instead of one `RunResult`. | `runtime_worker/executor.py`, `runtime_worker/bus.py`, capability `bulk`/`streaming` hint |
| **A-P3** | **Hard deadlines** | Wrap `plugin.execute(...)` in deadline-aware cancellation; timeout → `RetryableError`. | `runtime_worker/executor.py` |
| **A-P1** | **Temporal-backed ingestion** ✅ | Register `backfill_workflow`/`delta_workflow` as Temporal workflow + activities; deterministic `workflow_id` already exists. **Decision: Temporal is confirmed** (see A-P1 note). **Done (Milestone 1).** | `services/ingestion/.../workflow.py` + Temporal adapter/worker |
| **A-P2** | **Retry orchestration** ✅ | Consumer on `cf.results.*` re-enqueues `retryable_error` with incremented `attempt`, capped exponential backoff → DLQ. **Done (Milestone 2)** — new `retry-orchestrator` service, durable Postgres side-store, live-verified. | `services/retry-orchestrator/`, `RunRequest.attempt` |
| **A-P4** | Ingestion throughput | Bounded-concurrency fan-out per page + batched embed/upsert. | `.../ingestion/workflow.py` |
| **A-P5** | Partition fan-out | Scheduler emits one `RunRequest` per plan partition; workers parallelize across replicas. | scheduler dispatch, `ExecutionPlan.partitions` |

**Already resilient (do not rebuild):** durable per-connector checkpoints (DB-backed
`checkpoints/store.py`), error taxonomy → DLQ, at-least-once Kafka (manual commit +
idempotent producer + `acks=all`), rate-limit backoff (`cf_sdk/retry.py` + scheduler
token bucket), idempotent upserts, anti-token-passthrough, policy gate, JIT credentials.

### A-P1 decision note — Temporal for durability (CONFIRMED)

**Driver:** clients will hand us **terabytes** of data per corpus. A long backfill can run
for hours/days; a worker *will* die mid-run. Coarse cursor checkpoints alone are not enough —
we need durable orchestration that resumes exactly where it left off, with heartbeating,
activity-level retries, and run visibility. **We are adding Temporal.**

**This is not a new decision — it's already sanctioned:**

- **ADR-0001 (Python-only stack):** *"Orchestration: Kubernetes; workflows via `temporalio`
  Python SDK,"* and the **Temporal server** is listed as an operated third-party binary
  (alongside Kafka / Vault / Postgres).
- **`phased_implementation.md` Phase 13:** Enterprise Memory ingestion is defined as
  *"Temporal-orchestrated backfill + delta workers"* with workflow id
  `ingest.{tenant}.{connector}.{corpus}`; the scheduler is *"asyncio + Temporal worker"*;
  `Gate.HUMAN`/`Gate.JIT` runs resume via **Temporal signal**.
- **`services/ingestion/pyproject.toml`:** already anticipates it — *"A Temporal adapter will
  live behind an optional `temporal` extra when it lands."*

**Current state:** NOT wired yet — `workflow.py` is a plain in-process async runner; today's
durability is only the per-page cursor checkpoint (coarse resume). A-P1 closes that gap.

**Scope of A-P1:**

1. Add `temporalio` behind an optional **`temporal` extra** on `services/ingestion` (and the
   scheduler) — no hard dependency for CI/offline dev.
2. Register `backfill_workflow` / `delta_workflow` as a Temporal **workflow + activities**;
   the deterministic `workflow_id` already exists, so the swap is mostly mechanical.
3. Run a **Temporal server** in the deploy stack (dev via `docker-compose`; prod as an
   ADR-sanctioned operated dependency).
4. **Keep the in-process async runner as a fallback** so tests and locked-down/offline
   deployments never hard-require a Temporal server.

**Guarantees this buys at TB scale:** durable resume after worker death, heartbeating +
activity retries, no unbounded in-memory accumulation (pairs with A-P0 streaming sink),
exactly-effect-once via idempotent upsert, and per-workflow visibility for long ingests.

**Fallback (only if a deployment forbids operating Temporal):** a Postgres-backed durable
saga/job table or Kafka-offset-driven resumable stages — both weaker on heartbeating,
retries, and visibility. Default is Temporal per ADR-0001.

---

## 3. Workstream B — Connection Discovery & Handles ("Pinkfish-like")

Full detail in [`connector_discovery.md`](../connectors/connector_discovery.md). Condensed build phases.

| Phase | Deliverable | Acceptance |
|---|---|---|
| **B-D1** | **Connection Handle** (`cxn_…`): `handle` field on `GET /v1/connectors`; `ControlPlaneBridgeDispatcher` resolves the `connection` arg → instance (tenant-checked), strips it before `:execute`; §2.4 selection rules. | Named handle runs the tool; wrong-tenant handle → `CONNECTION_NOT_FOUND`; single-connection calls still work with no arg. |
| **B-D2** | **`cf-sidekick`** embedded MCP server: `capabilities_discover` + `capability_details` (v1 lexical ranking), tenant-scoped. | NL query returns the right tool + valid handles; ranking + tenant-scope unit tests. |
| **B-D3** | Console: handle column + copy on Connections; **"Expose via MCP"** toggle; per-tenant `enum` of handles in `tools/list`. | Operator exposes a 2nd connection from the UI; both handles appear in `tools/list` for that tenant only. |
| **B-D4** *(opt)* | v2 embeddings discovery via Enterprise Memory (P6), v1 fallback. | Semantic query with no keyword overlap still finds the tool. |

**Non-negotiable invariants (from §5 of the source):** tenant-bound handle resolution,
no credentials in the handle, scope check orthogonal to handle, whitelist-first exposure,
audit records the resolved connection.

---

## 4. Workstream C — Integration Landscape rollout

Full matrix in [`integration-landscape.md`](../connectors/integration-landscape.md). Group the ~40
systems by the doc's own **Phase** column into onboarding waves. Each connector follows
the **9-method contract** and reuses one of a few reference templates.

### 4.1 Connector archetypes (pick the closest reference)

| Archetype | Mechanism | Reference connector | Landscape examples |
|---|---|---|---|
| **API-tool (bounded)** | REST/Graph/Table paged reads | `github`, `servicenow` | ServiceNow, Teams/Slack, Genesys, monitoring/APM, cost/billing |
| **Document ingestion (bulk)** | paged corpus → Enterprise Memory | `sharepoint` | Knowledge (SharePoint/Confluence/file shares) |
| **Object storage (bulk/file)** | list/get objects, STS role | `aws-s3` | AWS, MFT/SFTP, software distribution |
| **CDC / DB** | logical replication / SQL | `postgres-cdc` | MS SQL (565), Oracle (499), backup tooling |
| **Event stream (event-in)** | webhook / EventBridge / Kafka | (P2/P3 receiver) | ServiceNow webhooks, log/event pipeline, Genesys notifications |

### 4.2 Onboarding waves (from the doc's Phase column)

| Wave | Systems (representative) | Depends on |
|---|---|---|
| **Foundation** | ServiceNow (core), Knowledge ingestion, AWS/IAM, Vault broker, IdP/SSO (read), Model gateway, Enterprise Memory | A-P0/P3/P1, B-D1 |
| **W1** | SAP (read), Genesys CX, Teams/Slack, Email/Graph, monitoring/APM, ServiceNow webhooks, iPaaS coexist | Foundation + A-P2 |
| **W2** | Endpoint/EUC, MDM, DB fleets (verify), VDI, PKI, backup, client-owned agents (A2A) | W1 + A-P4/P5 |
| **W3** | Network mgmt, firewall, NAC, DB ops (write), Terraform/IaC | W2 + full gates/approvals |

**Per-connector definition of done:** 9-method contract + unit tests (fake transport);
`register.sh` runbook; package-seeder wiring; catalog publish + worker subscription;
bulk connectors route through the **streaming/ingestion** path (never buffering
`:execute`); exposed via MCP whitelist only when required; live E2E with real creds.

---

## 5. Master sequencing & dependency graph

```
Milestone 0 (foundation slice, blocks bulk):
  A-P0  streaming sink + bulk guardrail        ─┐
  A-P3  enforced deadlines                      ─┤ (fast, safety)
                                                 │
Milestone 1 (durable bulk + front door):        │
  A-P1  Temporal ingestion                       ├─► C-Foundation connectors
  B-D1  connection handles                       │   (ServiceNow, Knowledge, AWS)
  B-D2  cf-sidekick discovery                    │
                                                 │
Milestone 2 (self-healing + breadth):            │
  A-P2  retry orchestrator                        ├─► C-W1 connectors
  B-D3  console expose/handles UI                 │
                                                 │
Milestone 3 (scale-out):                         │
  A-P4  ingestion concurrency                     ├─► C-W2 / C-W3 connectors
  A-P5  partition fan-out                         │
  B-D4  semantic discovery (opt)                  ┘
```

**Rule of thumb:** never onboard a *bulk* landscape connector until A-P0/P1 are in;
never onboard a *write/action* connector (W3) until gates/approvals + A-P2 are in.

---

## 6. New-tenant lifecycle — register once, call **durably** at call time

This is the end-to-end story that ties A + B + C together. Scenario: **tenant `acme`**
onboards, registers an `aws-s3` connection (`aws-s3-eu`) against our S3 connector, and an
agent later calls it durably.

### 6.1 Stage 1 — Onboard the tenant (one-time, operator)

1. Create tenant `acme` in the control plane (tenant row + isolation boundary).
2. Ensure the target **connector package is published** to the catalog
   (`POST /v1/connectors:register` via package-seeder or `register.sh`). The package
   is tenant-agnostic; the *connection* below is tenant-scoped.

### 6.2 Stage 2 — Register the connection (credentials + config)

1. **Seed secrets into Vault** (never into config). For S3 that's the STS role /
   external-id; for ServiceNow an OAuth client secret; for SharePoint an Entra client
   secret. Each becomes a `vault://…` reference.
2. **Create the connection instance** against the connector, e.g.
   `POST /v1/connectors` with `{ package: "aws-s3", tenant: "acme", name: "aws-s3-eu",
   values: {region, bucket, role_arn, …}, secret_refs: { …: "vault://…" } }`.
   - The instance id is **durable (Postgres-backed, B.M5)** → it survives restarts.
   - **Workstream B:** the control plane derives a **Connection Handle**
     `cxn_<base32(instance_id)>` and surfaces it on `GET /v1/connectors` and in the
     console (copy-to-clipboard). No new storage — it's an encoding of the instance id.
3. **Validate** — the connector's `validate()` runs against the config so a bad role or
   scope fails at registration, not at call time.

### 6.3 Stage 3 — Expose for MCP (whitelist-first, optional)

Nothing is agent-callable by default. To let agents use it (Workstream B §4.2):
- **Console toggle** "Expose via MCP" on the connection (writes `mcp_admin` registry), or
- **Seed knob** `CF_MCP_S3_CONNECTIONS: "aws-s3-eu"`.

Only after this does the handle appear in `tools/list` (in the per-tenant `enum`) and in
discovery — and only for tenant `acme`.

### 6.4 Stage 4 — Discover (agent, Workstream B)

```text
Agent: "pull today's files from our EU ingest bucket"
  → tools/call cf-sidekick.capabilities_discover {query:"…EU ingest bucket"}
  → match: aws-s3__list_objects
     connections: [ {handle:"cxn_9m1a3x8f2q7k", name:"aws-s3-eu"} ]   # acme-scoped only
```

### 6.5 Stage 5 — Call it **durably** at call time (A + B together)

This is the critical path. Two shapes, both durable, differing by volume.

#### (a) Bounded read — the tool path (e.g. `list_objects`, `list_incidents`)

```text
tools/call aws-s3__list_objects
  { "connection":"cxn_9m1a3x8f2q7k", "prefix":"ingest/2026-07-19/" }

northbound-mcp (ControlPlaneBridgeDispatcher):           [Workstream B]
  1. scope check   mcp:call:aws-s3__list_objects          (authz — orthogonal to handle)
  2. resolve handle cxn_… → instance, assert tenant==acme, pkg==aws-s3
  3. anti-passthrough scrub; strip `connection` arg
  4. POST /v1/connectors/{instance_id}:execute
     └─ enqueue RunRequest on cf.runs.aws-s3  (Kafka, at-least-once)

runtime-worker:                                           [Workstream A]
  5. executor: validate → plan → execute, under a HARD DEADLINE (A-P3)
  6. Vault broker mints short-lived STS creds per run (no creds in handle)
  7. bounded result streamed back as RunResult on cf.results.aws-s3
  8. transient failure → RetryableError → retry-orchestrator re-enqueues
     with backoff (A-P2); terminal → cf.dlq.aws-s3 (replayable)

audit: mcp.tool.invoked { tool, connection: cxn_9m1a3x8f2q7k, run_id }  [Workstream B §5]
```

Durability guarantees on this path: **at-least-once delivery**, **idempotent producer**,
**enforced deadline**, **auto-retry with backoff before DLQ**, **DLQ + replay** for
terminal failures, **per-run brokered credentials**.

#### (b) Bulk / long-running — the ingestion path (e.g. Knowledge backfill, DB extract)

Bulk **must not** use the buffering `:execute` path (A-P0 guardrail). Instead:

```text
Trigger ingest(tenant=acme, connector=…, corpus=…)
  → Temporal workflow  ingest.acme.<connector>.<corpus>   (A-P1, deterministic id)

per page (streaming, memory-bounded):                     [Workstream A]
  source.pages(since=cursor)
    → parse → chunk → classify → DLP → idempotent upsert into Enterprise Memory
    → checkpoint next_cursor at page boundary (durable)
  worker dies mid-run? Temporal + cursor checkpoint resume from last page — no data loss
  page-level concurrency + partition fan-out for throughput (A-P4/P5)
  at-least-once + idempotent upsert (by doc_id/chunk_id) ⇒ safe redelivery
```

Durability guarantees on this path: **no unbounded in-memory accumulation**, **durable
workflow resume after crash**, **exactly-effect-once via idempotent upsert**, **cursor
checkpoint per page**, **DLP/residency enforced on ingest**.

### 6.6 What each workstream contributed to that single call

| Concern | Provided by |
|---|---|
| "Which account do I run against?" (handle) | **B** — Connection Handle |
| "Which tool answers my task?" | **B** — `cf-sidekick` discovery |
| "Am I allowed to call it?" (scope) + tenant isolation + audit | **B** invariants + existing security model |
| "It runs even at TB scale, survives crashes, retries, never loses data" | **A** — streaming sink, Temporal, retry orchestrator, deadlines, checkpoints, DLQ |
| "There's actually an S3/ServiceNow/SAP connector to call" | **C** — landscape rollout |

---

## 7. Cross-cutting definition of done

- [ ] **A:** bulk cannot run on buffering `:execute`; bulk streams to a sink; long ingests
      resume automatically after worker kills; retryable runs self-heal before DLQ; every
      run honors a hard deadline; load test = multi-TB corpus + induced kills + 429/5xx →
      zero data loss and complete resume.
- [ ] **B:** a tenant with ≥2 connections on one connector selects by handle; wrong-tenant
      handle is indistinguishable from nonexistent; discovery is tenant-scoped and
      whitelist-respecting; audit records the resolved connection.
- [ ] **C:** each onboarded system meets the per-connector DoD (§4.2); bulk connectors use
      the ingestion path; write/action connectors ship only behind gates/approvals.
- [ ] **New-tenant walkthrough (§6) passes end-to-end** for at least one connector per
      archetype (API-tool, document, object-store, CDC, event).

## 8. Key risks & mitigations

| Risk | Mitigation |
|---|---|
| Onboarding bulk connectors before A-P0/P1 | Gate C-Foundation bulk on A milestone 0/1; guardrail refuses bulk on `:execute`. |
| Temporal introduces operational weight | Keep the plain async runner as fallback; deterministic `workflow_id` makes the swap mechanical. |
| Handle leakage across tenants | Tenant-bound resolution + `CONNECTION_NOT_FOUND` parity (no existence oracle); per-request `enum`. |
| Landscape breadth stalls hardening | Fixed capacity reserved for A milestones each cycle; C waves explicitly depend on A milestones. |
| Write/action blast radius (network, firewall, DB ops) | These are W3 only, behind gates/approvals + JIT credentials + dry-run. |

---

## 9. Path to world-class (optional — beyond A+B+C)

A+B+C make the **platform core** world-class and, for governed/regulated enterprise
integration, arguably **ahead of Pinkfish** on security, governance, and fault tolerance
(Vault brokerage + anti-passthrough, OpenFGA/OPA + gates/SoD, Temporal-durable ingestion
with DLQ + at-least-once + idempotent upsert, DLP/residency on ingest).

What A+B+C **don't** fully deliver is the *product* dimension that also makes a platform
feel "world-class like Pinkfish." These are optional follow-on investments — mostly
sustained effort, not architecture — and are **not** required for the core plan:

| # | Investment | Why it matters | Rough shape |
|---|---|---|---|
| **W-1** | **Connector breadth + maintenance engine** | The real moat: leaders ship *hundreds* of connectors kept green as vendor APIs drift. C is ~40 curated. Breadth without maintenance rots. | Scaffold/SDK to `C × 10`; per-connector contract tests against sandbox/live APIs in CI; schema-drift detection + auto-update; deprecation policy. |
| **W-2** | **Self-serve 3-legged (user-delegated) OAuth onboarding** | Our model is service-account / client-credentials + Vault (great for enterprise system accounts). Pinkfish's per-user "click to connect" delegated OAuth + token refresh is a different UX we lack. | OAuth authorization-code flow, per-user connection instances, refresh-token rotation in Vault, consent UX in the console. Lower priority for the current landscape (mostly service accounts). |
| **W-3** | **Published TB/PB-scale benchmark** | Our durability is world-class *by design*; it's world-class *in fact* only once proven. Turns a credible claim into a proof point. | Multi-TB corpus ingest with induced worker kills + upstream 429/5xx → zero data loss + complete resume; publish throughput/latency/cost numbers (satisfies the §7 A-DoD load test). |
| **W-4** *(nice-to-have)* | **Ecosystem & product surface** | Marketplace/community connectors, no-code builder polish, SLA/observability dashboards, cost controls, certifications (SOC2/ISO). Makes the platform *feel* world-class beyond the engine. | Connector marketplace + provenance vetting; operator dashboards; compliance attestations. |

**Positioning guidance.** If the target is *"the most governed, durable, MCP-native
connector platform for regulated enterprises,"* A+B+C already gets there and it's a
sharper, more defensible position than out-breadthing Pinkfish/Fivetran. If the target is
*"match Pinkfish's catalog + self-serve SaaS UX,"* prioritize **W-1 → W-2 → W-3** after the
core plan. **W-4** is opportunistic.

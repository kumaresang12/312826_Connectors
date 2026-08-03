# ITSM — ServiceNow (ITSM · CMDB · Change · KB)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-31).
> Source of truth: `connectors/servicenow/src/cf_connector_servicenow/connector.py`.

| Field | Value |
|---|---|
| Domain | ITSM |
| Connector package | `servicenow` **v0.4.0** |
| Plan phase | Foundation |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — Read + Write + Ingestion + Event-in built, all capabilities classified; Action lane not built; KB uses Table API (not KM API) |

## Plan says
- **HOW**: **P1** Table API **+ KM API** → curated MCP tools; **P6** KB incremental sync on `sys_updated_on` → Enterprise Memory.
- **Auth**: OAuth2 client-credentials app (OAuth Application User bound; Vault-held).
- **Direction**: **R / W / Action / Event**.

## What's built (code audit)
| Capability | Mode | Lane | Classification / gate | Table / API |
|---|---|---|---|---|
| `list_incidents` | BATCH (offset pagination) | R | READ · auto | Table API `/api/now/table/incident` |
| `list_changes` | BATCH (offset pagination) | R | READ · auto | Table API `/api/now/table/change_request` |
| `get_record` | REQUEST_RESPONSE | R | READ · auto | Table API `/api/now/table/{table}/{sys_id}` |
| `sync_kb` | BATCH (resumable, `sys_updated_on` watermark) | R + P6 | READ · auto | Table API on `kb_knowledge` |
| `create_incident` | REQUEST_RESPONSE | W | WRITE · **human**, blast LOW | `POST /api/now/table/incident` |
| `update_incident` | REQUEST_RESPONSE | W | WRITE · **human**, blast MEDIUM | `PATCH /api/now/table/incident/{sys_id}` |
| `create_change` | REQUEST_RESPONSE | W | WRITE · **human**, blast MEDIUM | `POST /api/now/table/change_request` |
| `ingest_events` | WEBHOOK | Event-in | EVENT | inbound (no outbound creds) |

- **Auth implemented**: `auth_mode=oauth` (default, client-credentials **and** password grant) **or** `auth_mode=basic` (HTTP Basic for dev instances). `client_secret` / `password` held in Vault via `secret_refs`, resolved at run time; connector performs its own token exchange at `{instance}/oauth_token.do`. ✅ Superset of the plan.
- **Ingestion**: ✅ `IngestionSpec(corpus="kb_knowledge", capability="sync_kb", cursor_field="sys_updated_on", doc_id_field="sys_id", body_field="text", body_mime="text/html", acl_field="kb_knowledge_base", sensitivity=INTERNAL)`.
- **Write transport**: the connector's `HTTPClient` protocol now carries a JSON-body `post` and a `patch`, because the pre-existing `post` was form-encoded for the OAuth token exchange only. The write lane validates its input before any call: `short_description` required on creates, `sys_id` plus at least one column on updates, scalars only (no nested objects), `None` values dropped, and reserved keys refused.
- **Tests**: 1 test file, fake-HTTP; covers the write lane's happy paths, input guards, `plan_id` stability, and the HTTP-status→SDK-error mapping.

## Auth model (Q2)
**Today the connector auth model is OAuth2 (+ HTTP Basic for dev). There is no mTLS.**
Source: `connectors/servicenow/.../connector.py` `spec()` + `../connectors/servicenow/connection.md`.

| Auth path | Config | Secret (Vault KV) | Header sent | Use |
|---|---|---|---|---|
| **OAuth2 client-credentials** (default, matches plan) | `auth_mode=oauth`, `grant_type=client_credentials`, `client_id` | `client_secret` | `Authorization: Bearer <token>` | production ITSM |
| **OAuth2 password grant** | `auth_mode=oauth`, `grant_type=password`, `client_id`, `username` | `client_secret`, `password` | `Authorization: Bearer <token>` | legacy/dev |
| **HTTP Basic** | `auth_mode=basic`, `username` | `password` | `Authorization: Basic base64(user:pass)` | developer instances |

- The connector performs its **own token exchange** at `{instance}/oauth_token.do`; credentials are **always Vault refs**, never inline.
- **mTLS is NOT implemented.** The connector document expects OAuth2 (client-credentials) as the production model; mutual-TLS / client-certificate auth is not a supported `auth_mode`. If a client mandates mTLS to the instance (or via a reverse proxy), that is an **upgrade item** — add a `mtls` auth mode wiring a client cert/key from Vault into the HTTP transport.

**Answer:** OAuth2 ✅ (client-credentials, as the plan expects) — **not** mTLS. mTLS would be a new auth mode.

## Connection surfaces — how it can be driven (Q3)
The same connector instance is reachable three ways. Read/action capabilities run **asynchronously** through the control plane (Kafka `cf.runs.servicenow` → runtime-worker → `cf.results.*`); the surfaces differ only in how you submit and collect the run.

| Surface | Who uses it | Entry point | Result model | Docs |
|---|---|---|---|---|
| **1. MCP** (agent tool plane) | LLM agents / MCP clients | `tools/call` `servicenow__<capability>` on `northbound-mcp` | server-side polls the run to terminal, returns records synchronously | `../connectors/servicenow/mcp.md` |
| **2. REST** (northbound API) | services, scripts, integrations | `POST /v1/connectors/{instance}:execute` then `GET /v1/runs/{run_id}` | explicit client-side polling | `../connectors/servicenow/rest.md` |
| **3. Pipeline / events** | trigger-driven flows | a **`Pipeline`** (`POST /v1/pipelines`) whose trigger is manual, a schedule, or a matched `cf.events.*` envelope; **in:** `ingest_events` fed from client AWS ingress → `southbound-events`; **out:** the pipeline's sinks (governed memory, and `connection.write` back into a system) | fan-out recorded per sink on the `PipelineRun` | `../connectors/pipelines.md`, `../connectors/servicenow/events.md`, `webhook.md` |

- **MCP** and **REST** are two front-ends over the *same* async execute path — pick MCP for agents, REST for system-to-system.
- The **pipeline** surface is the "sink runs only when triggered" model, and it is now built rather than designed: triggers (P3), per-pipeline sink fan-out (P2), and a governed `connection.write` sink with human approval (P4) all ship. See [`../connectors/pipelines.md`](../connectors/pipelines.md); the visual builder in `../connectors/connector-sink.md` is still design-stage.

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| **R** read | ✓ | ✅ | 4 read capabilities, all classified `READ` |
| **W** write | ✓ | ✅ | `create_incident`, `update_incident`, `create_change` — `WRITE`, `gate: human` |
| **Action** | ✓ | ❌ | no `resolve_incident`, `add_work_note` — the state-transition verbs |
| **Event** in | ✓ | ✅ | `ingest_events` (incident + `em_alert`) |

## Write & Action (Q1) — write lane shipped, action lane open
The three write capabilities are built and classified. What remains is the
**Action** lane: the verbs that transition state rather than set columns.

| Capability | Mode | Lane | Table API | Status |
|---|---|---|---|---|
| `create_incident` | REQUEST_RESPONSE | W | `POST /api/now/table/incident` | ✅ built (v0.4.0) |
| `update_incident` | REQUEST_RESPONSE | W | `PATCH /api/now/table/incident/{sys_id}` | ✅ built (v0.4.0) |
| `create_change` | REQUEST_RESPONSE | W | `POST /api/now/table/change_request` | ✅ built (v0.4.0) |
| `resolve_incident` | REQUEST_RESPONSE | Action | `PATCH` state→resolved (+ close notes) | ❌ open |
| `add_work_note` | REQUEST_RESPONSE | Action | `PATCH` `work_notes` | ❌ open |

Mechanically the two open ones are `update_incident` with a fixed column set,
but the naming is the point: an approver reading "resolve incident INC0012345"
decides better than one reading an opaque column patch, so they earn their own
capabilities rather than being left to the caller to express.

### How the write lane is reachable (and deliberately not)
Because these declare `gate: human`, the manifest gate is authoritative and the
surfaces enforce it:

| Surface | Behaviour for a `gate: human` write | Verified on the local stack |
|---|---|---|
| **Pipeline** `connection.write` sink | ✅ the supported path — parks the run on the two-phase approval gate, binds the grant to a payload digest, resumes after a human decides | not yet for ServiceNow |
| **REST** `:execute` | ⛔ **403** with a problem document pointing at the pipeline path — control-plane-api refuses a direct execute of an approval-gated capability rather than persisting a run nothing will approve | ✅ all three writes 403, `list_incidents` still 200 |
| **MCP** `tools/call` | not exposed — `northbound-mcp` filters `WRITE`/`ACTION` out of the tool plane, so the agent plane cannot reach them at all | ✅ tool list shows only `list_incidents`, `list_changes`, `get_record` |

The refusal is fail-open on *unknown* metadata only: an instance pinned to an
unpublished version, or a capability absent from the manifest, still executes.

**Existing connections do not get the write lane for free.** A connector
instance pins a `package_version`, and gate resolution reads the manifest of
that pinned version. The local stack's `acme-servicenow-dev` was created
against `0.3.0`, so after the package-seeder publishes `0.4.0` it still
exposes four read capabilities and no writes. Repin it:

```bash
curl -X POST "$CONTROL/v1/connectors/$ID:upgrade?target_version=0.4.0" \
  -H "Authorization: Bearer $TOK"
```

That is also the pitfall behind the fail-open branch above: an instance left on
an older version is not refused, it simply cannot name a gated capability.

The console sees the gate too: `CapabilityOut` now carries `gate` and
`blast_radius` alongside `classification`, so a capability picker can mark the
writes as approval-only instead of letting an operator discover it from the
403.

Who asked is now recorded: northbound-rest puts its verified principal on the
`RunRequest`, and the runtime worker prefers it over `guard_inputs.subject`
when naming the requester on an approval, so a card reads `user:alice` rather
than `system:runtime-worker:{tenant}`.

### What the platform now provides for these (pipelines P4)

The consuming half of this gap is closed. `connection.write`
([`../connectors/pipelines.md` §4.2](../connectors/pipelines.md#42-the-write-sink-and-its-approval-gate-as-built-p4))
is built and live-verified: a pipeline can run another connection's
write/action capability per record, with `{{field}}` mapping from the source
records, a fan-out cap, an `Idempotency-Key` per write, and a **two-phase
approval gate** that parks the run, binds the grant to a digest of the exact
payloads, and resumes it after a human decides — surviving a restart. The
approvals decision endpoint is now authenticated too.

Adding the remaining action capabilities is **purely connector work**; nothing
further is needed in the pipeline plane. To be usable as a write sink target a
capability needs only:

| Requirement | Met by the v0.4.0 writes |
|---|---|
| `classification` = `WRITE` or `ACTION` (not `READ`) | ✅ all three are `WRITE`; pipeline create-time validation refuses a read-only capability in a write sink |
| a flat-ish `input` schema | ✅ input is a flat column map, so the sink's `map` binds `{{source.field}}` → column directly |
| `gate` = `human` or `jit` for the destructive ones | ✅ `gate: human` — the manifest's gate is authoritative, a pipeline config cannot opt out of it |

A worked mapping:

```jsonc
{ "sink_type": "connection.write",
  "config": { "connection_id": "itsm-prod", "capability": "create_incident",
              "map": { "short_description": "{{summary}}",
                       "urgency": "{{priority}}",
                       "correlation_id": "cf-{{source_id}}" },
              "max_writes": 25 } }
```

Because these capabilities declare `gate: human`, that sink is gated whether or
not the pipeline asks for it.

## Gaps / deviations
1. **KB via Table API, not KM API** — `sync_kb` reads the `kb_knowledge` table over the Table API, skipping the Knowledge Management API (`/api/sn_km_api/...`). Works for ingestion but loses KM-specific article versioning/workflow/view semantics.
2. **No Action lane** — the "R/W/Action/Event" cell is now accurate except for Action; today it's **R + W + Event**.
3. **Writes are pipeline-only** — a `gate: human` capability cannot be driven from MCP (filtered out of the tool plane) or from REST `:execute` (403). That is the intended posture, but it means the write lane has no unattended path at all, including for a trusted service caller.
4. **Gate enforcement is a refusal, not a hold** — `GateResolver` in runtime-worker can block a run in-process until a grant arrives, but it is not wired into the production worker composition; the durable gate lives in the pipeline plane, which is why `:execute` refuses instead of parking.
5. Transport naming drift: plan says NATS (`conn.servicenow.*`); platform actually uses Kafka `cf.events.*`.

## Upgrade path (to production)
1. Add the two **Action** capabilities — `resolve_incident`, `add_work_note` — as named `PATCH`es with fixed column sets, `classification=ACTION`, `gate: human`. The write lane's `_plan_write` / `_execute_write` already carry the validation, digest and error mapping they need.
2. Optionally switch `sync_kb` to the **KM API** if article workflow/version fidelity is needed.
3. Add live-instance cassette/integration tests against a developer instance; the current suite is fake-HTTP only, so no real Table-API response shape or ACL/role failure has been exercised.
4. Pin OAuth Application User roles (`snc_platform_rest_api_access` + `itil`) — the write lane needs `itil`, and a role shortfall arrives as a 403 that `_classify_http` reports as an `AuthError`, so it will read like a credential problem rather than a missing role.
5. Client prereq (per §3): OAuth app + rate-limit agreement with the ServiceNow platform owner.

## Pinkfish-style readiness (Q4)
"Pinkfish-style" = pick a connector in a wizard → provide credentials → connect it to sinks → drive it from MCP/REST, with sinks running as pipeline steps only when triggered. Where ServiceNow stands against that bar:

| Capability of a Pinkfish-style integration | ServiceNow today | Gap |
|---|---|---|
| Appears in the connector catalogue / wizard | ✅ in `/connectors` catalogue | — |
| Credentialed via a guided form → Vault | ✅ New-connection wizard writes `secret_refs` | — |
| Reachable as **MCP tools** | ✅ `servicenow__*` reads | writes are filtered out of the tool plane by design |
| Reachable as **REST** | ✅ `:execute` + poll for reads | `:execute` refuses the gated writes (403 → pipelines) |
| **Read** data out | ✅ 4 read capabilities + KB ingestion | — |
| **Write / act** back into the system | ✅ 3 write capabilities, gated and refused on the direct path | the Action verbs (`resolve_incident`, `add_work_note`) are still missing, and **no write has hit a real instance** — reads have (`list_incidents` succeeds against `dev340723.service-now.com` over HTTP Basic) |
| **Event-triggered** pipelines (in) | ✅ `ingest_events`, now bound to pipeline triggers (P3) | intake is client-AWS queue-drain, not a turnkey HMAC receiver |
| **Fan-out to multiple sinks** on trigger | ✅ per-pipeline fan-out with per-sink outcomes (P2) | no visual builder yet (P6) |
| Governance on actions (approvals, DLP, classification) | ✅ every capability classified; writes carry `gate: human` and blast radius; approvals wired for pipeline writes (P4) | DLP/classify steps still ingestion-only, not pipeline-level (P5) |

**Verdict: bi-directional end to end, unverified against a real instance.**
"ServiceNow incident event → create a change in ServiceNow, approved by a
human" is now expressible with built parts only: `ingest_events` feeds a
trigger (P3), the pipeline fans out to sinks (P2), and a `connection.write`
sink runs `create_change` behind the two-phase approval gate (P4) whose
requester is the real caller. What's left:

1. **A real instance for the writes** — the read lane is live-verified against
   `dev340723.service-now.com`, but the write lane has only ever seen a fake
   HTTP client. Until that instance has accepted a `create_incident`, the
   payload shape, role requirements and response envelope are assumptions.
   Note the seeded connection authenticates with `auth_mode=basic`, so a write
   there also exercises a path the plan does not consider production-grade.
2. **The Action verbs** — `resolve_incident` and `add_work_note`, so an
   approver sees an intent rather than a column patch.
3. **Reusable DLP/classify steps** (P5) — approvals are wired, the transform
   steps are not yet pipeline-level.
4. **Visual pipeline/sink builder** (P6) — the wizard in
   `../connectors/connector-sink.md` to make "connect to sinks, run on trigger"
   a UI gesture rather than API wiring.

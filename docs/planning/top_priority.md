# Top Priority Connectors — Next Build Set

**Purpose:** Define the next connector build priority list — **SharePoint,
ServiceNow, S3, GitHub** — and pin each one to the platform's integration
patterns (P1–P6) and its concrete ingestion lane(s): **Batch**,
**Eventstream**, or **Other (API / SDK)**. This is the actionable
"what we build next and how" companion to the broader register.

**Version:** 1.0 · **Date:** 2026-07-15

**Companion docs:**
- `docs/planning/connector_integration_plan.md` — the full P1–P6 pattern register
  and the ~40-connector master integration matrix.
- `docs/planning/priority_connections.md` — the PM's first-set requirements mapped
  to patterns and waves.
- `docs/connectors/memory_connector_integration.md` — the durable-state
  prerequisites (Parts A–D) and the real-connector demo path.

> **Prerequisite gate.** Per `docs/connectors/memory_connector_integration.md`,
> durable state (control-plane Postgres, DLQ retention, approvals,
> connection registry, checkpoints that survive restart) is a **hard
> prerequisite** before any of these is called "integrated." The
> `postgres-cdc` reference connector already proves the end-to-end
> runtime path (real slot → `ChangeEvent` → checkpoint/resume); these
> four are the next real-target connectors onto that same rail.

---

## 1. Scope

Four connectors, in priority order:

1. **SharePoint** — Microsoft 365 document repository.
2. **ServiceNow** — ITSM / CMDB / Change / Knowledge Base.
3. **S3** — AWS object storage (buckets/objects).
4. **GitHub** — source, issues, PRs, and repo documents.

Each is delivered as one connector package implementing the canonical
9-method runtime contract (`spec` / `validate` / `discover` / `plan` /
`execute` / `checkpoint` / `health` / `upgrade` / `teardown`), and each
exposes **one or more ingestion lanes** depending on the use case.

---

## 2. Ingestion lanes — terminology

The PM framing of "Batch / Eventstream / other" maps onto the platform's
existing patterns and the runtime contract as follows:

| Lane | What it means here | Runtime shape | Platform pattern |
|---|---|---|---|
| **Batch** | Scheduled full / incremental / delta pull of records or documents. Resumable via a durable cursor. | A read capability that pages results and persists a cursor through `checkpoint` (like `list_orders` + checkpoint, or the delta-sync loop). | **P1** (API reads) and/or **P6** (ingestion → Enterprise Memory) |
| **Eventstream** | Near-real-time change delivery: provider pushes events to us (webhook / notification) or we consume a continuous stream. | An inbound webhook receiver (HMAC-verified) → normalized event, or a `stream_changes`-style continuous capability. | **P2** (webhook → NATS) and/or **P3** (stream) |
| **Other (API / SDK)** | On-demand reads/writes/actions invoked by an agent as MCP tools; native cloud SDK with short-lived roles. | Request/response capabilities surfaced as typed MCP tools. | **P1** (REST/API), **P4** (SDK / IAM-role) |

> A connector commonly ships **more than one lane**. E.g. ServiceNow is
> API tools (Other) **and** event webhooks (Eventstream) **and** KB delta
> sync (Batch). We build the lanes incrementally, not all at once.

Standardization anchors (unchanged across all four):
- **Auth:** every credential resolves from **Vault** (`vault://…`); no
  static secrets in config.
- **Events:** normalized onto NATS JetStream subjects
  `conn.<connector>.<tenant>.<entity>.<verb>`.
- **Documents:** Batch document lanes flow through the shared
  parse → chunk → sensitivity-classify → ACL-capture → embed pipeline
  into per-tenant Enterprise Memory, citations preserved.
- **Actions/writes:** human-/JIT-gated through the Teams approval surface.

---

## 3. Per-connector build spec

### 3.1 SharePoint  *(Priority 1)*

Microsoft 365 document repository. Primary value is **knowledge
ingestion**; the eventstream lane keeps the index fresh.

| Lane | Pattern | Mechanism |
|---|---|---|
| **Batch** *(primary)* | **P6** | Microsoft Graph **delta query** per drive/site (`/delta` tokens) → full weekly + incremental delta sync → parse → chunk → classify (honour MIP sensitivity labels) → capture ACLs → embed → upsert into Enterprise Memory. |
| **Eventstream** *(fast-follow)* | **P2** | Graph **change notifications** (subscription/webhook, HMAC-validated) → `conn.sharepoint.<tenant>.item.changed` → triggers a targeted delta pull (notifications are hints, delta is the source of truth). |
| **Other (API)** | **P1** | Read tools: list sites/drives/lists, fetch item metadata/content, search — as typed MCP tools for on-demand agent reads. |

- **Auth:** Microsoft Entra app registration, application permissions
  `Sites.Read.All` / `Files.Read.All` (read-scope), client secret or
  certificate in Vault.
- **Direction:** Read (ingest). No writes in this increment.
- **Capabilities (contract):** `discover` → sites/drives; `plan`/`execute`
  → `sync_documents` (delta), `list_sites`, `get_item`; `checkpoint`
  stores the per-drive Graph delta token.
- **Cursor / resume:** the Graph delta token is the durable cursor —
  exactly the pattern `postgres-cdc` proves with the replication slot.
- **Prerequisites:** Entra app + admin consent; sensitivity-label →
  policy mapping; freshness SLO (target ≤15 min delta, weekly full).
- **Open items:** OneDrive vs. site-collection scope; large-file /
  binary parsing budget; tenant-by-tenant residency of embeddings.

### 3.2 ServiceNow  *(Priority 2)*

ITSM / CMDB / Change / KB. The Foundation anchor for triage workflows —
build all three lanes as one increment.

| Lane | Pattern | Mechanism |
|---|---|---|
| **Other (API)** *(primary)* | **P1** | Table API + Knowledge Management API → curated typed MCP tools: read incidents/changes/CMDB CIs, create/update records, run named actions (R/W/Action). |
| **Eventstream** | **P2** | ServiceNow Business Rule → outbound REST → our HMAC receiver → `conn.servicenow.<tenant>.<table>.<verb>` → Temporal triage trigger. EventBridge in-region; MID server if on-prem. |
| **Batch** | **P6** | Knowledge Base incremental sync keyed on `sys_updated_on` → Enterprise Memory (KB articles as agent knowledge, citations preserved). |

- **Auth:** OAuth2 client-credentials app in ServiceNow (OAuth
  Application User bound; roles `snc_platform_rest_api_access` + `itil`),
  webhook shared secret — all Vault-held.
- **Direction:** R / W / Action / Event.
- **Capabilities:** `discover` → tables/scopes; `execute` →
  `list_incidents`, `get_ci`, `create_incident`, `update_record`, …;
  KB sync capability with `sys_updated_on` checkpoint.
- **Cursor / resume:** `sys_updated_on` high-water mark for the KB batch
  lane; idempotency keys on writes.
- **Prerequisites:** OAuth app + rate-limit agreement; Business
  Rules/webhook subscription; MID server decision (on-prem);
  SoD review of any write scopes.
- **Open items:** which tables are in scope at P1; write/action
  allowlist and approval gating; CMDB read breadth.

### 3.3 S3  *(Priority 3)*

AWS object storage. Two distinct use cases: **object ingestion** (files
in a bucket → memory) and **event-driven processing** (new object →
pipeline).

| Lane | Pattern | Mechanism |
|---|---|---|
| **Batch** *(primary)* | **P4** + **P6** | AWS SDK (STS-assumed role) `ListObjectsV2` paginate → `GetObject` → parse → chunk → classify → embed. Cursor = continuation token + last-modified / ETag high-water mark. |
| **Eventstream** | **P2 / P3** | **S3 Event Notifications** → EventBridge / SQS / SNS → our consumer → `conn.s3.<tenant>.object.created|removed` → triggers targeted object fetch + ingest. |
| **Other (SDK)** | **P4** | Object tools: list/head/get object, list buckets/prefixes — typed MCP tools with STS short-lived creds. |

- **Auth:** **IAM role via Vault AWS engine / IRSA** — STS-assumed,
  short-lived, **no static keys**. Least-privilege per bucket/prefix.
- **Direction:** Read (list/get/ingest). Writes out of scope initially.
- **Capabilities:** `discover` → buckets/prefixes; `execute` →
  `sync_objects` (batch), `get_object`, `list_objects`; `checkpoint`
  stores continuation token + last-modified watermark.
- **Cursor / resume:** continuation token + `LastModified`/ETag; the
  eventstream lane is at-least-once (SQS redelivery), dedup on object key
  + version id.
- **Prerequisites:** IAM role + trust policy for STS; Vault AWS engine
  enabled; EventBridge/SQS wiring for the event lane; bucket allowlist.
- **Open items:** cross-account bucket access; object-size / content-type
  ingestion budget; SSE-KMS decrypt permissions.

### 3.4 GitHub  *(Priority 4)*

Source, collaboration, and repo documents. Strong across all three lanes.

| Lane | Pattern | Mechanism |
|---|---|---|
| **Other (API)** *(primary)* | **P1** | GitHub REST + GraphQL → typed MCP tools: repos, issues, PRs, commits, checks, file contents (R/W/Action, e.g. comment/label/open-PR under approval gating). |
| **Eventstream** | **P2** | GitHub **webhooks** (HMAC `X-Hub-Signature-256`) for push / pull_request / issues / release → `conn.github.<tenant>.<event>` → Temporal triggers. |
| **Batch** | **P6** | Repo document ingestion: markdown/docs/wikis (and optionally code) → parse → chunk → classify → embed into Enterprise Memory; incremental on commit SHA / `updated_at`. |

- **Auth:** **GitHub App** (installation token, preferred) or
  fine-grained PAT — Vault-held; webhook secret in Vault.
- **Direction:** R (→ W/Action under approval).
- **Capabilities:** `discover` → orgs/repos; `execute` →
  `list_issues`, `get_pull_request`, `get_contents`, `sync_repo_docs`,
  and gated write tools; `checkpoint` stores per-repo commit SHA /
  `updated_at` / issues `since` cursor.
- **Cursor / resume:** per-repo `since` / commit SHA high-water mark;
  webhook events are hints that trigger targeted reads.
- **Prerequisites:** GitHub App registration + installation on the org;
  webhook endpoint + secret; scope decision (read-only vs. write tools).
- **Open items:** GitHub Enterprise (server) vs. cloud; rate-limit /
  secondary-limit handling; which write actions are in P1 vs. deferred.

---

## 4. Summary matrix

| Connector | Batch (P1/P6) | Eventstream (P2/P3) | Other API/SDK (P1/P4) | Auth (Vault) | Direction | Primary lane |
|---|---|---|---|---|---|---|
| **SharePoint** | ✅ Graph delta → Memory | ✅ Graph change notifications | ✅ site/file read tools | Entra app (Graph read) | R | Batch (P6) |
| **ServiceNow** | ✅ KB `sys_updated_on` sync | ✅ Business-Rule webhooks | ✅ Table/KM API tools | OAuth2 client-cred | R/W/Action/Event | Other (P1) |
| **S3** | ✅ ListObjects paginate → Memory | ✅ S3 notifications → EventBridge/SQS | ✅ object SDK tools | Vault AWS STS role | R | Batch (P4+P6) |
| **GitHub** | ✅ repo-doc ingest on SHA | ✅ HMAC webhooks | ✅ REST/GraphQL tools | GitHub App / PAT | R (→ W/Action) | Other (P1) |

Cross-cutting per lane:
- **Batch** connectors all reuse the same checkpoint/resume contract the
  `postgres-cdc` demo proves; documents flow the shared ingestion pipeline.
- **Eventstream** connectors all land on the HMAC inbound receiver →
  NATS subject convention; events are treated as *hints* that trigger
  authoritative reads (idempotent, at-least-once).
- **Other/API** connectors all surface as typed MCP tools; writes/actions
  are approval-gated.

---

## 5. Recommended build sequencing

1. **SharePoint (Batch/P6) first** — highest knowledge value, and it
   exercises the delta-cursor + document-ingestion pipeline end-to-end
   (the natural next proof after `postgres-cdc`'s slot cursor).
2. **ServiceNow (API/P1 + events/P2)** in parallel — Foundation anchor;
   API reads + webhooks + KB sync as one increment.
3. **S3 (Batch + events)** — validates the Vault AWS STS engine and the
   S3-notification → NATS event lane (reusable for all P4 cloud sources).
4. **GitHub (API + webhooks)** — rounds out the eventstream/webhook
   pattern and repo-doc ingestion.

Each lands as: manifest/`spec` → `validate`/`discover` → the primary lane
capability with `checkpoint` → health → package-seeder publish → demo
runbook (mirror `docs/runbooks/demo-postgres-cdc.md`).

---

## 6. Open items to confirm before build

1. **SharePoint:** Entra app + admin consent; MIP sensitivity-label →
   policy mapping; residency of per-tenant embeddings.
2. **ServiceNow:** OAuth app + rate-limit agreement; in-scope tables;
   on-prem MID server decision; write/action allowlist + SoD.
3. **S3:** IAM role + STS trust policy; Vault AWS engine enablement;
   EventBridge/SQS wiring; bucket/prefix allowlist; SSE-KMS decrypt.
4. **GitHub:** cloud vs. Enterprise Server; GitHub App registration +
   install; webhook secret; read-only vs. write-tool scope.
5. **Shared:** confirm the durable-state gate (Parts A–D) is landed so
   checkpoints, DLQ retention, approvals, and the connection registry
   survive restart before onboarding any of these end-to-end.

# Priority Connections — Build First (PM Requirements)

**Purpose:** Capture the connector requirements handed over by the PM
(screenshot below) as the **first set of connections to create**, and
map each one onto the platform's existing integration patterns (P1–P6)
and wave plan so build work can start immediately.

**Version:** 1.0 · **Date:** 2026-07-13

**Companion docs:**
- `docs/planning/connector_integration_plan.md` — the full P1–P6 pattern
  register and per-connector integration matrix (~40 connectors).
- `docs/connectors/memory_connector_integration.md` — durable-state prerequisites
  (Parts A–D) that must land before real-connector onboarding.

> **Prerequisite gate.** Per `docs/connectors/memory_connector_integration.md`,
> durable state (control-plane Postgres, DLQ, approvals, connections
> registry) is a **hard prerequisite** for calling any connector
> "integrated." These priority connections are the *first* to build,
> but their end-to-end onboarding starts only after that persistence
> work (Parts A–D) is landed.

---

## 1. Source (PM screenshot)

![PM connector requirements](../assets/pm-connector-requirements.png)

---

## 2. Requirements — verbatim transcription

The table below is a faithful transcription of the screenshot.

| Requirement | PM connector type | Pri. |
|---|---|---|
| **ITSM** (ServiceNow, Jira, Remedy) | API (or MCP) | P1 |
| **CMDB** | API | P1 |
| **Document repositories** (SharePoint, Confluence, Google Drive, OneDrive, Box) | Document | P1 |
| **Monitoring tools** (Splunk, Datadog, Dynatrace, AppDynamics, Prometheus) | API → Event Stream | P1→P2 |
| **Ticket history** | API | P1 |
| **PDFs, spreadsheets, diagrams** | Document | P1 |
| **Structured data** | API / SQL | P1 |
| **SME interview transcripts** | Document | P1 |

> **Terminology note.** The PM's "Pri." column (P1/P2) denotes **product
> priority**, which is *distinct* from the platform's "P1–P6" in
> `connector_integration_plan.md` (those are **integration patterns**).
> Section 3 disambiguates by mapping each requirement to the correct
> integration pattern.

---

## 3. Mapping to platform integration patterns & waves

Each PM requirement is mapped to the integration mechanism(s) from
`docs/planning/connector_integration_plan.md` §1 and the target wave.

| # | PM requirement | PM type | PM pri. | Platform pattern | Direction | Target wave | Notes |
|---|---|---|---|---|---|---|---|
| 1 | **ITSM** — ServiceNow, Jira, Remedy | API (or MCP) | P1 | **P1** REST/API → MCP | R/W/Action | Foundation → W1 | ServiceNow is the Foundation anchor (already scoped). Jira/Remedy are new adapters on the same P1 shape. Events (§P2) follow in W1. |
| 2 | **CMDB** | API | P1 | **P1** REST/API → MCP | R (→ Action) | Foundation | ServiceNow CMDB rides the same OAuth app + Table API as ITSM; treat as one integration increment with row 1. |
| 3 | **Document repositories** — SharePoint, Confluence, Google Drive, OneDrive, Box | Document | P1 | **P6** Ingestion sync → Enterprise Memory | R | Foundation | SharePoint delta-query / Confluence CQL cursor already scoped. Google Drive / OneDrive / Box are new P6 source adapters (parse → chunk → classify → ACL capture → embed). |
| 4 | **Monitoring tools** — Splunk, Datadog, Dynatrace, AppDynamics, Prometheus | API → Event Stream | P1→P2 | **P1** reads, then **P2** alert webhooks (→ **P3** log stream) | R/Event | W1 → W2 | Read tools first (P1), then alert webhooks (P2, HMAC) → `conn.monitoring.*.alert.fired`. Bulk log stream is P3/W2. **Confirm vendor set** with client. |
| 5 | **Ticket history** | API | P1 | **P1** REST/API → MCP; optionally **P6** for KB/text | R | Foundation → W1 | Closed/historical tickets via ITSM API (paginated read). If used as agent knowledge, also ingest via P6 into Enterprise Memory. |
| 6 | **PDFs, spreadsheets, diagrams** | Document | P1 | **P6** Ingestion sync → Enterprise Memory | R | Foundation | Binary/document parsing (`cf-parse`) → chunk → classify → embed. Diagrams may need OCR/vision extraction — flag as an open capability. |
| 7 | **Structured data** | API / SQL | P1 | **P1** (API) and/or Vault **DB engine** (SQL); bulk via **P6-buy** (Fivetran) | R (→ Action) | W1 (API) / W2 (SQL) | Allowlisted diagnostic reads via ephemeral Vault SQL logins; bulk replication to lakehouse is a buy decision (Fivetran). |
| 8 | **SME interview transcripts** | Document | P1 | **P6** Ingestion sync → Enterprise Memory | R | Foundation | Transcript files → parse → chunk → classify (sensitivity) → embed, citations preserved. Confirm source of truth (file share vs. upload). |

---

## 4. Grouping for build

Three natural build tracks emerge:

### Track A — API/MCP connectors (pattern P1)
Rows **1, 2, 5, 7 (API lane)**. Manifest-defined HTTP clients →
curated typed MCP tools. **ITSM + CMDB + ticket history collapse into
one ServiceNow increment** (shared OAuth app + Table API); Jira and
Remedy are additional P1 adapters of the same shape.

### Track B — Document ingestion (pattern P6 → Enterprise Memory)
Rows **3, 6, 8**. Temporal-orchestrated sync → parse → chunk →
sensitivity-classify → ACL-capture → embed → upsert with citations.
SharePoint/Confluence adapters exist in scope; Google Drive, OneDrive,
Box, and generic file/PDF/spreadsheet/transcript sources are new
source adapters on the same P6 pipeline (`cf-parse` + `cf-dlp` +
Enterprise Memory).

### Track C — Monitoring (P1 read → P2 events → P3 stream)
Row **4**. Phased within itself: read tools (W1) → alert webhooks
(W1/W2) → bulk log stream (W2). **Blocked on vendor confirmation.**

---

## 5. Open items to confirm before build

1. **Vendor confirmation (row 4):** which of Splunk / Datadog /
   Dynatrace / AppDynamics / Prometheus are actually in the client's
   estate? Manifests are vendor-adapter-shaped, so framework work is
   not blocked, but adapter specifics are.
2. **ITSM breadth (row 1):** ServiceNow is anchored; confirm whether
   **Jira** and **Remedy** are both required at P1 or can trail.
3. **New P6 sources (rows 3, 6, 8):** Google Drive / OneDrive / Box
   OAuth app registrations + read scopes; owner for PDF/spreadsheet/
   diagram and SME-transcript source-of-truth (file share vs. upload
   portal).
4. **Diagram extraction (row 6):** does "diagrams" require OCR / vision
   parsing? If so, scope a new ingestion capability.
5. **Structured-data lane (row 7):** decide API-first vs. Vault DB
   engine vs. Fivetran buy per source system.
6. **Persistence prerequisite:** confirm Parts A–D of
   `docs/connectors/memory_connector_integration.md` are landed before onboarding
   any of these end-to-end (checkpoints, DLQ retention, approvals,
   connection registry must survive restart).

---

**Next step:** once vendors (item 1) and ITSM breadth (item 2) are
confirmed, open the ServiceNow (ITSM + CMDB + ticket history) increment
and the P6 document-ingestion increment in parallel — they share no
prerequisites beyond the durable-state gate.

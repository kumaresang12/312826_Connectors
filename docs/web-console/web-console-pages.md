# Web Console — Page Specification

> **Purpose.** This document is the single source of truth for the web
> console UI. For every page it lists (a) what the user should see on
> the page, (b) the primary user actions, and (c) the **real** REST
> endpoints that back it, verified byte-exact against the shipped
> control plane routers (`services/control-plane-api/src/control_plane_api/routers/`).
>
> If an endpoint is not in the table below, it is not shipped and the UI
> must not depend on it.

## Related documents

- `docs/web-console/Web_page.md` — original page inventory (broader; some endpoints
  aspirational).
- `docs/web-console/web-console-api-plan.md` — 4-phase gateway roadmap
  (Phases A–D landed as commits `f6583ac`, `ccf46bd`, `0915ff5`,
  `0d92482`).
- `docs/planning/phased_implementation.md` — control-plane phased plan
  (Phases 1–16 shipped).

## Conventions

- **Base URL.** All endpoints are served by the control-plane API at
  `/v1/…`. The console talks to a single origin; there is no separate
  gateway service.
- **Auth.** OIDC bearer token in `Authorization: Bearer <jwt>`. The
  `tid` (tenant) claim drives row-level scoping server-side. PATs
  (`/v1/pats`) are accepted for CLI/CI but the browser uses OIDC.
- **Error shape.** RFC 7807 ProblemDetail
  (`application/problem+json`); the UI renders `title` + `detail` and
  keys off `type` for programmatic handling.
- **Streaming.** Endpoints suffixed `/events` return
  `text/event-stream` (SSE). Use `EventSource` in the browser.
- **Roles referenced.** `viewer`, `operator`, `approver`, `admin`,
  `security`, `platform`. Role gating is enforced server-side; the UI
  hides actions the caller cannot perform (derive from
  `/v1/rbac/bindings` for the current subject).
- **Path convention `POST /…:action`.** Colon-suffix routes are RPC-style
  actions on a resource (`:validate`, `:execute`, `:graduate`,
  `:release`, `:purge`, `:revoke`). This is a deliberate REST style
  used across the control plane.

---

## Page map (at a glance)

| # | Section | Pages | MVP |
|---|---|---|---|
| 1 | Foundation | Login, Tenant switcher, Home, Global search, Profile & PATs | 3 of 5 |
| 2 | Connectors | Catalog, Type detail, Create wizard, Instance list, Instance detail, Edit/Upgrade, Teardown | 4 |
| 3 | Runs & execution | Runs list, Run detail (SSE), Plan preview, Trigger run, Checkpoints | 2 |
| 4 | Discovery & schema | Discover output, Lineage graph, Dataset lineage | 1 |
| 5 | Security & access | Secret refs, Rotation status, RBAC, Approvals inbox, Approvals history, Audit log | 3 |
| 6 | DLP & residency | DLP policies, DLP findings, Residency rules, Quarantine browser | 2 |
| 7 | Reliability | DLQ browser, DLQ detail, Replay, Health board, Alerts active, Alert history | 3 |
| 8 | Wave graduation | Waves overview, Wave detail, Graduate, Reject, Rollback | 0 |
| 9 | MCP tool plane | Servers, Tools, Invocations, Policies | 0 |
| 10 | Observability | Traces list, Trace detail, Grafana embeds | 1 |
| 11 | Admin | Tenants, Quotas, Feature flags/Settings, Version & doctor, Templates, Packages | 1 |
| 12 | Developer | API explorer, Webhooks, SDK/CLI downloads | 0 |

**MVP subset (7 pages)** unblocks the daily operator loop: Home,
Connector list + detail, Runs list + run detail, DLQ browser, Alerts
active, Approvals inbox, Audit log.

---

## 1. Foundation

### 1.1 Login / SSO callback

- **Show:** OIDC-provider redirect; on callback, exchange code for token
  and store in memory (never `localStorage`).
- **Actions:** Sign in, sign out.
- **Endpoints:** External IdP only. After login, call
  `GET /v1/system/version` as a liveness check.

### 1.2 Tenant switcher (top bar, present on every page)

- **Show:** Dropdown of tenants the user belongs to; current tenant
  highlighted.
- **Actions:** Switch tenant (re-scopes every page).
- **Endpoints:**
  - `GET /v1/tenants` — list tenants visible to the caller.
  - `GET /v1/tenants/{tenant_id}` — detail for the selected tenant.

### 1.3 Home / overview dashboard *(MVP)*

- **Show:** Four cards — connectors by status, running runs, active
  alerts, current wave. Below: recent runs table (10 rows) and recent
  audit events (10 rows).
- **Actions:** Click-through into each panel.
- **Endpoints:**
  - `GET /v1/connectors` — count by `status`.
  - `GET /v1/runs?status=running` — running-run count and preview.
  - `GET /v1/alerts/active` — firing-alert count and severity mix.
  - `GET /v1/waves` — current wave banner.
  - `GET /v1/audit?limit=10` — recent activity feed.

### 1.4 Global search (command palette, Cmd/Ctrl-K)

- **Show:** Inline results grouped by kind (connectors, runs, datasets,
  secret refs, DLQ ids).
- **Actions:** Jump to any result.
- **Endpoints:**
  - `GET /v1/search?q=<term>&kind=<kind>&limit=<n>` — federated search.

### 1.5 User profile / API tokens *(MVP-adjacent)*

- **Show:** Profile card (subject, tenant, roles) and a table of PATs
  with name, scopes, created, last used, expires.
- **Actions:** Create PAT (returns plaintext once), revoke PAT.
- **Endpoints:**
  - `POST /v1/pats` — create; response is the only time the token is
    shown.
  - `GET /v1/pats` — list mine.
  - `GET /v1/pats/{pat_id}` — detail.
  - `POST /v1/pats/{pat_id}:revoke` — revoke.

---

## 2. Connectors

### 2.1 Connector catalog (browse)

- **Show:** Grid/list of connector **types** with capability badges
  (batch, cdc, streaming, chunking), owner, latest version.
- **Actions:** Filter by capability, open type detail, launch create
  wizard.
- **Endpoints:**
  - `GET /v1/packages` — installed connector packages (each package is
    a connector type family).
  - `GET /v1/packages/{name}/versions` — version list per type.
  - `GET /v1/templates` — starter cookiecutters (link out to
    scaffolding).

### 2.2 Connector type detail

- **Show:** Spec JSON schema (rendered as a form preview), supported
  capabilities, required scopes, lifecycle stage per version.
- **Actions:** Copy sample config, "Create instance of this type".
- **Endpoints:**
  - `GET /v1/packages/{name}/versions/{version}` — full spec + metadata.
  - `POST /v1/packages/{name}/versions/{version}/lifecycle` — admin only
    (promote/deprecate).

### 2.3 Create connector instance (wizard) *(MVP)*

- **Show:** 4-step wizard — Type → Config → Secrets → Validate/Discover
  preview.
- **Actions:** Resolve `SecretRef`s (pick existing or mint new), run
  validate, run discover, save.
- **Endpoints:**
  - `GET /v1/secret-refs` (alias) or `GET /v1/secrets/refs` — pick
    existing refs.
  - `POST /v1/secret-refs` (alias) or `POST /v1/secrets/refs` — mint
    new.
  - `POST /v1/connectors` — create instance.
  - `POST /v1/connectors/{instance_id}:validate` — run validate.
  - `POST /v1/connectors/{instance_id}:discover` — preview discovered
    datasets.

### 2.4 Connector instance list *(MVP)*

- **Show:** Table — name, type, status, wave, owner, last run, health
  dot. Filter by status, wave, owner.
- **Actions:** Row → detail, bulk pause (admin).
- **Endpoints:**
  - `GET /v1/connectors?status=&wave=&owner=` — filtered list.

### 2.5 Connector instance detail *(MVP)*

- **Show:** Header (name, type, version, wave, status) plus tabs:
  1. Overview — spec summary, capability badges, last 5 runs.
  2. Config — rendered config with secret refs masked.
  3. Runs — see §3.1 filtered to this connector.
  4. Health — SLO dots (latency, freshness, error rate).
  5. Checkpoints — CDC / pagination cursors.
  6. Audit — recent audit events for this instance.
- **Actions:** Edit, upgrade, teardown, run now, view plan.
- **Endpoints:**
  - `GET /v1/connectors/{instance_id}` — main record.
  - `GET /v1/connectors/{instance_id}/health` — health rollup.
  - `GET /v1/connectors/{instance_id}/checkpoints` — cursors.
  - `GET /v1/runs?connector={instance_id}` — runs tab.
  - `GET /v1/audit?resource=connector:{instance_id}` — audit tab.

### 2.6 Edit config / upgrade

- **Show:** JSON editor with diff against current; version picker for
  upgrade with dry-run diff.
- **Actions:** Save patch, upgrade (with rollback checkbox).
- **Endpoints:**
  - `PATCH /v1/connectors/{instance_id}` — config edit.
  - `POST /v1/connectors/{instance_id}:upgrade` — version bump.

### 2.7 Teardown

- **Show:** Confirmation with drain plan (open runs, checkpoints, DLQ
  entries that will be orphaned).
- **Actions:** Confirm teardown.
- **Endpoints:**
  - `POST /v1/connectors/{instance_id}:teardown` — graceful drain.
  - `DELETE /v1/connectors/{instance_id}` — hard delete (admin only,
    after teardown).

---

## 3. Runs & execution

### 3.1 Runs list *(MVP)*

- **Show:** Table — run id, connector, status, started, duration, rows,
  errors. Filters: connector, status, time window.
- **Actions:** Row → detail; cancel running run (operator).
- **Endpoints:**
  - `GET /v1/runs?connector=&status=&since=` — filtered list.

### 3.2 Run detail *(MVP)*

- **Show:** Timeline of `plan → execute → checkpoint`; live event
  stream; metrics (rows, bytes, lag); linked traces.
- **Actions:** Follow live, jump to trace, open connector, retry from
  checkpoint.
- **Endpoints:**
  - `GET /v1/runs/{run_id}` — run record.
  - `GET /v1/runs/{run_id}/events` — **SSE** event stream.
  - `GET /v1/traces?run_id={run_id}` — linked traces (see §10).

### 3.3 Plan preview

- **Show:** Planned batches / partitions / row estimates before
  execution.
- **Actions:** Approve and execute.
- **Endpoints:**
  - `POST /v1/connectors/{instance_id}:plan` — dry-run planner.

### 3.4 Trigger run

- **Show:** Small dialog with param overrides.
- **Actions:** Execute.
- **Endpoints:**
  - `POST /v1/connectors/{instance_id}:execute` — enqueue run.

### 3.5 Checkpoint browser

- **Show:** Table of checkpoints (offset, LSN, watermark, timestamp).
- **Actions:** Rewind to checkpoint (admin), copy value.
- **Endpoints:**
  - `GET /v1/connectors/{instance_id}/checkpoints` — list.

> **Schedule editor** (`GET/PUT /v1/connectors/{id}/schedule`) is not
> yet shipped and is intentionally omitted from this doc. Track under
> Phase 5.5 follow-ups if required.

---

## 4. Discovery & schema

### 4.1 Discover output

- **Show:** Tree/table of discovered datasets, columns, types; per-
  dataset row count estimate.
- **Actions:** Copy dataset name, add to connector plan filter.
- **Endpoints:**
  - `POST /v1/connectors/{instance_id}:discover` — returns the
    discovery payload.

### 4.2 Dataset lineage

- **Show:** Directed graph — upstream connector → topic/stream → sinks;
  per-node last-updated timestamp.
- **Actions:** Click node to open connector or dataset.
- **Endpoints:**
  - `GET /v1/lineage?dataset=<namespace>/<name>` — edges for a dataset.
  - `GET /v1/lineage/dataset/{namespace}/{name}` — node-centric view.
  - `GET /v1/lineage/run/{run_id}` — lineage produced by a single run.
  - `POST /v1/lineage/events` — collector ingest (server-to-server,
    not called from the UI but useful for the "push a test event" dev
    tool).

> **Schema registry browser** (`/v1/schemas/...`) is not shipped by
> the control plane; it will land with the `schema-registry-proxy`
> service in Phase 5.5. Do not build the schema page until that lands.

---

## 5. Security & access

### 5.1 Secret references

- **Show:** Table of `SecretRef`s — id, path (Vault mount + key), type,
  age, next rotation, last verified. Values are **never** shown.
- **Actions:** Create ref, view rotation status.
- **Endpoints:**
  - `GET /v1/secret-refs` (alias) or `GET /v1/secrets/refs` — list.
  - `POST /v1/secret-refs` (alias) or `POST /v1/secrets/refs` — create.

### 5.2 Rotation status

- **Show:** Per-ref detail — age, rotation policy, next rotation ETA,
  last verified, verification history (last N).
- **Actions:** Force-verify (admin), pause auto-rotation (admin).
- **Endpoints:**
  - `GET /v1/secret-refs/{ref_id}/rotation` — rotation status.

### 5.3 RBAC — roles & bindings

- **Show:** Two tables — Roles (name, permissions) and Bindings
  (subject → role → resource scope).
- **Actions:** Create role, bind subject to role (admin only).
- **Endpoints:**
  - `GET /v1/rbac/roles` — list roles.
  - `POST /v1/rbac/roles` — create role.
  - `GET /v1/rbac/bindings` — list bindings.
  - `POST /v1/rbac/bindings` — create binding.

### 5.4 Approvals inbox *(MVP)*

- **Show:** Pending approval requests — requester, scope, resource,
  requested TTL, business justification.
- **Actions:** Approve (with granted TTL), reject, comment.
- **Endpoints:** Approvals are surfaced via the audit + policy plane
  today; a dedicated `/v1/approvals` router is on the Phase 5.5 backlog.
  Until it lands, the inbox is best rendered from
  `GET /v1/audit?action=approval.requested&state=pending` and decisions
  are recorded via `POST /v1/policies/evaluate` with the elevation
  bundle. **Do not ship this page as MVP-blocking until the router
  lands** — track under the same follow-up as the schema registry.

### 5.5 Approvals history

- **Show:** Decided approvals with actor, granted TTL, resource, expiry.
- **Endpoints:** `GET /v1/audit?action=approval.decided&since=` until
  the dedicated router ships.

### 5.6 Audit log viewer *(MVP)*

- **Show:** Filterable table — timestamp, actor, action, resource,
  outcome; JSON drawer on row click.
- **Actions:** Export CSV/JSON (admin).
- **Endpoints:**
  - `GET /v1/audit?actor=&action=&resource=&since=&until=&limit=` —
    filtered list.

---

## 6. DLP & residency

### 6.1 DLP policies

- **Show:** Policy list — name, detectors (regex / classifier), action
  (redact / block / quarantine), scope, updated.
- **Actions:** Create, edit, delete (security role).
- **Endpoints:**
  - `GET /v1/dlp/policies` — list.
  - `POST /v1/dlp/policies` — create.
  - `GET /v1/dlp/policies/{name}` — detail.
  - `PUT /v1/dlp/policies/{name}` — update.
  - `DELETE /v1/dlp/policies/{name}` — delete.

### 6.2 DLP findings *(MVP-adjacent)*

- **Show:** Triage queue — connector, severity, policy, detector,
  record hash (never the payload), first-seen, count.
- **Actions:** Acknowledge, escalate, jump to quarantine entry.
- **Endpoints:**
  - `GET /v1/dlp/findings?connector=&severity=&since=` — filtered
    queue.
  - `POST /v1/dlp/findings` — programmatic ingest (used by scanners,
    not the UI).

### 6.3 Residency rules

- **Show:** Table — rule id, tenant scope, dataset selector, allowed
  regions, enforcement (`warn` / `block`).
- **Actions:** Create, edit, delete (security role).
- **Endpoints:**
  - `GET /v1/residency/rules` — list.
  - `POST /v1/residency/rules` — create.
  - `GET /v1/residency/rules/{rule_id}` — detail.
  - `PUT /v1/residency/rules/{rule_id}` — update.
  - `DELETE /v1/residency/rules/{rule_id}` — delete.

### 6.4 Quarantine browser

- **Show:** Table — entry id, connector, policy, reason, region,
  captured at, size. Payload preview only after explicit "reveal"
  click (audited).
- **Actions:** Release (re-inject downstream), purge (destroy).
- **Endpoints:**
  - `GET /v1/quarantine` — list.
  - `POST /v1/quarantine` — programmatic ingest.
  - `GET /v1/quarantine/{entry_id}` — detail (auditable reveal).
  - `POST /v1/quarantine/{entry_id}:release` — release.
  - `POST /v1/quarantine/{entry_id}:purge` — purge.

---

## 7. Reliability — DLQ, replay, health, alerts

### 7.1 DLQ browser *(MVP)*

- **Show:** Table — connector, reason class, first-seen, last-seen,
  count. Group-by reason toggle.
- **Actions:** Select rows for replay, jump to detail.
- **Endpoints:** DLQ is served by the `dlq-replay` service (Phase 5.5);
  the control plane does not proxy it yet. Until then, page is a
  read-only view backed by
  `GET /v1/audit?action=dlq.parked&since=`. **Do not ship as MVP** until
  `/v1/dlq` lands.

### 7.2 DLQ message detail

- **Show:** Payload preview (redacted), headers, exception with stack,
  retry history.
- **Endpoints:** Blocked on `/v1/dlq/{id}` (Phase 5.5).

### 7.3 Replay job

- **Show:** Filter builder (connector + reason + time), rate-limit
  slider, estimated message count.
- **Actions:** Kick off replay, watch progress.
- **Endpoints:** Blocked on `POST /v1/dlq:replay` (Phase 5.5).

### 7.4 Health board

- **Show:** Grid of connector health tiles (green/amber/red) with SLO
  burn.
- **Endpoints:**
  - `GET /v1/connectors` — list.
  - `GET /v1/connectors/{instance_id}/health` — per-tile status
    (fanout).

### 7.5 Alerts — active *(MVP)*

- **Show:** Firing alerts — severity, connector/tenant, started,
  runbook link.
- **Actions:** Silence (admin), open runbook, open connector.
- **Endpoints:**
  - `GET /v1/alerts/active` — currently firing.
  - `GET /v1/alerts/{fingerprint}` — detail.

### 7.6 Alert history

- **Show:** All alert events with resolved timestamps for post-mortems.
- **Endpoints:**
  - `GET /v1/alerts?since=&until=&severity=` — historical query.

---

## 8. Wave graduation

### 8.1 Waves overview

- **Show:** Wave 1..N cards — population, gate scores (rows: latency,
  error rate, freshness), SLO status, blockers.
- **Endpoints:**
  - `GET /v1/waves` — wave list with rolled-up gate state.

### 8.2 Wave detail

- **Show:** Cohort membership, per-gate scores, blockers with links,
  proposed graduation history.
- **Endpoints:**
  - `GET /v1/waves/{graduation_id}` — one wave/graduation record.
  - `GET /v1/graduation/latest/{package}/{capability}` — latest
    graduation for a specific package + capability.
  - `GET /v1/graduation/by-package/{package}` — history for a package.

### 8.3 Propose / graduate / reject / rollback

- **Show:** Confirmation dialog with the decision payload; the button
  set is gated by the caller's role (`approver` / `admin`).
- **Endpoints:**
  - `POST /v1/graduation/propose` — propose a new graduation.
  - `POST /v1/graduation/{graduation_id}/apply` — apply.
  - `POST /v1/graduation/{graduation_id}/reject` — reject.
  - `POST /v1/graduation/{graduation_id}/rollback` — rollback.
  - Console-friendly aliases (same behavior, shorter paths):
    - `POST /v1/waves/{graduation_id}:graduate`
    - `POST /v1/waves/{graduation_id}:reject`
    - `POST /v1/waves/{graduation_id}:rollback`

---

## 9. MCP tool plane

### 9.1 MCP servers

- **Show:** Registered `northbound-mcp` instances — id, tenant, base
  URL, health, registered by, registered at.
- **Actions:** Register (admin), deregister.
- **Endpoints:**
  - `GET /v1/mcp/servers` — list.
  - `POST /v1/mcp/servers` — register.
  - `DELETE /v1/mcp/servers/{server_id}` — deregister.

### 9.2 Exposed tools

- **Show:** Tools published by each server — name, input schema,
  required scopes.
- **Endpoints:**
  - `GET /v1/mcp/tools?server=` — filtered list.

### 9.3 Tool invocation log

- **Show:** Who/what called which tool — client identity, tool, args
  (redacted per policy), latency, outcome.
- **Endpoints:**
  - `GET /v1/mcp/invocations?since=&client=&tool=` — historical log.

### 9.4 Consent & scope policies

- **Show:** Which client identities can call which tools.
- **Endpoints:**
  - `GET /v1/mcp/policies` — list. Mutations (`POST/PUT`) will land
    when the northbound-mcp control surface graduates from read-only
    (tracked with Phase 5.5).

---

## 10. Observability

### 10.1 Traces list

- **Show:** Filterable table — trace id, run/connector, service, root
  span duration, error flag.
- **Endpoints:**
  - `GET /v1/traces?run_id=&connector=&since=&limit=` — filtered list.

### 10.2 Trace detail

- **Show:** Flamegraph / waterfall of spans; per-span attributes.
- **Endpoints:**
  - `GET /v1/traces/{trace_id}` — full trace tree.

### 10.3 Grafana embed *(MVP-adjacent)*

- **Show:** iframe of per-tenant Grafana dashboards (SSO-forwarded).
- **Endpoints:** External Grafana; no control-plane route.

### 10.4 Runbook index & Gameday

- **Show:** Static list of runbooks (`docs/runbooks/`) and gameday
  exercises (`docs/gameday/`) with copy-paste commands.
- **Endpoints:** Static from the mkdocs build.

---

## 11. Admin / platform

### 11.1 Tenants *(MVP-adjacent)*

- **Show:** Table of tenants — id, display name, status, created.
- **Actions:** Create (platform role).
- **Endpoints:**
  - `GET /v1/tenants` — list.
  - `POST /v1/tenants` — create.
  - `GET /v1/tenants/{tenant_id}` — detail.

### 11.2 Quotas

- **Show:** Per-tenant quota — global limits and per-connector
  overrides (rows/s, bytes/day, concurrent runs).
- **Actions:** Set/clear quota, set/clear per-connector override.
- **Endpoints:**
  - `GET /v1/tenants/{tenant_id}/quota` — read.
  - `PUT /v1/tenants/{tenant_id}/quota` — set global.
  - `DELETE /v1/tenants/{tenant_id}/quota` — clear global.
  - `PUT /v1/tenants/{tenant_id}/quota/{connector}` — set override.
  - `DELETE /v1/tenants/{tenant_id}/quota/{connector}` — clear
    override.

### 11.3 System settings

- **Show:** Scoped key/value table (SMTP, OIDC hints, feature flags).
- **Actions:** Set, clear (platform role).
- **Endpoints:**
  - `GET /v1/settings` — list all.
  - `GET /v1/settings/{scope}/{key}` — read one.
  - `PUT /v1/settings/{scope}/{key}` — write.
  - `DELETE /v1/settings/{scope}/{key}` — clear.

### 11.4 Version & doctor

- **Show:** Build/version panel and a "run doctor" button that shows
  each DoD-clause check pass/fail with detail.
- **Endpoints:**
  - `GET /v1/system/version` — build info.
  - `GET /v1/system/doctor` — live health / DoD-clause report.

### 11.5 Templates / cookiecutter registry

- **Show:** Cards for `connector-rest`, `connector-db-cdc`,
  `connector-streaming` with copy-paste `cookiecutter` command.
- **Endpoints:**
  - `GET /v1/templates` — starter list.

### 11.6 Packages (connector-type registry)

- **Show:** Installed connector packages with per-version lifecycle
  stage.
- **Actions:** Promote / deprecate a version (platform role).
- **Endpoints:**
  - `POST /v1/packages` — publish.
  - `GET /v1/packages` — list.
  - `GET /v1/packages/{name}/versions` — list versions.
  - `GET /v1/packages/{name}/versions/{version}` — version detail.
  - `POST /v1/packages/{name}/versions/{version}/lifecycle` —
    lifecycle transition.

### 11.7 Policies (OPA bundles)

- **Show:** Policy bundles — name, revision, published, evaluate
  playground.
- **Actions:** Upload/replace bundle, delete, dry-run evaluate.
- **Endpoints:**
  - `GET /v1/policies/bundles` — list.
  - `GET /v1/policies/bundles/{name}` — read.
  - `PUT /v1/policies/bundles/{name}` — upsert.
  - `DELETE /v1/policies/bundles/{name}` — delete.
  - `POST /v1/policies/evaluate` — dry-run evaluate.

---

## 12. Developer experience

### 12.1 API explorer

- **Show:** Embedded Swagger UI / ReDoc.
- **Endpoints:** `GET /openapi.json` (served by FastAPI at the app
  root; the control plane also exposes `/docs` and `/redoc`).

### 12.2 Webhook / event subscriptions

- **Not shipped yet** — `/v1/subscriptions` is on the Phase 5.5
  backlog. Do not build this page until the router lands.

### 12.3 SDK & CLI downloads

- **Show:** Static links to `cf` CLI binaries and `cf-sdk` install
  snippets from `docs/sdk/`.

---

## Endpoint-to-page cross-reference

Every path below is a real, registered route in
`services/control-plane-api/src/control_plane_api/routers/`.

| Method | Path | Router | Primary page(s) |
|---|---|---|---|
| GET | `/v1/tenants` | tenants | 1.2, 11.1 |
| POST | `/v1/tenants` | tenants | 11.1 |
| GET | `/v1/tenants/{tenant_id}` | tenants | 1.2, 11.1 |
| GET | `/v1/tenants/{tenant_id}/quota` | quotas | 11.2 |
| PUT | `/v1/tenants/{tenant_id}/quota` | quotas | 11.2 |
| DELETE | `/v1/tenants/{tenant_id}/quota` | quotas | 11.2 |
| PUT | `/v1/tenants/{tenant_id}/quota/{connector}` | quotas | 11.2 |
| DELETE | `/v1/tenants/{tenant_id}/quota/{connector}` | quotas | 11.2 |
| POST | `/v1/connectors` | connectors | 2.3 |
| GET | `/v1/connectors` | connectors | 1.3, 2.4, 7.4 |
| GET | `/v1/connectors/{instance_id}` | connectors | 2.5 |
| PATCH | `/v1/connectors/{instance_id}` | connectors | 2.6 |
| DELETE | `/v1/connectors/{instance_id}` | connectors | 2.7 |
| POST | `/v1/connectors/{instance_id}:validate` | connectors | 2.3 |
| POST | `/v1/connectors/{instance_id}:discover` | connectors | 2.3, 4.1 |
| POST | `/v1/connectors/{instance_id}:plan` | connectors | 3.3 |
| POST | `/v1/connectors/{instance_id}:execute` | connectors | 3.4 |
| POST | `/v1/connectors/{instance_id}:upgrade` | connectors | 2.6 |
| POST | `/v1/connectors/{instance_id}:teardown` | connectors | 2.7 |
| GET | `/v1/connectors/{instance_id}/health` | connectors | 2.5, 7.4 |
| GET | `/v1/connectors/{instance_id}/checkpoints` | connectors | 2.5, 3.5 |
| GET | `/v1/runs` | runs | 1.3, 2.5, 3.1 |
| GET | `/v1/runs/{run_id}` | runs | 3.2 |
| GET | `/v1/runs/{run_id}/events` (SSE) | runs | 3.2 |
| POST | `/v1/packages` | packages | 11.6 |
| GET | `/v1/packages` | packages | 2.1, 11.6 |
| GET | `/v1/packages/{name}/versions` | packages | 2.1, 11.6 |
| GET | `/v1/packages/{name}/versions/{version}` | packages | 2.2, 11.6 |
| POST | `/v1/packages/{name}/versions/{version}/lifecycle` | packages | 2.2, 11.6 |
| GET | `/v1/templates` | templates | 2.1, 11.5 |
| GET | `/v1/lineage` | lineage | 4.2 |
| GET | `/v1/lineage/dataset/{namespace}/{name}` | lineage | 4.2 |
| GET | `/v1/lineage/run/{run_id}` | lineage | 4.2 |
| POST | `/v1/lineage/events` | lineage | (collector, server-to-server) |
| GET | `/v1/secret-refs` | aliases | 2.3, 5.1 |
| POST | `/v1/secret-refs` | aliases | 2.3, 5.1 |
| GET | `/v1/secret-refs/{ref_id}/rotation` | secret_rotation | 5.2 |
| GET | `/v1/secrets/refs` | secrets | 2.3, 5.1 |
| POST | `/v1/secrets/refs` | secrets | 2.3, 5.1 |
| POST | `/v1/rbac/roles` | rbac | 5.3 |
| GET | `/v1/rbac/roles` | rbac | 5.3 |
| POST | `/v1/rbac/bindings` | rbac | 5.3 |
| GET | `/v1/rbac/bindings` | rbac | 5.3 |
| GET | `/v1/audit` | audit | 1.3, 2.5, 5.4, 5.5, 5.6, 7.1 |
| POST | `/v1/policies/evaluate` | policies | 5.4, 11.7 |
| PUT | `/v1/policies/bundles/{name}` | policies | 11.7 |
| GET | `/v1/policies/bundles/{name}` | policies | 11.7 |
| DELETE | `/v1/policies/bundles/{name}` | policies | 11.7 |
| GET | `/v1/policies/bundles` | policies | 11.7 |
| GET | `/v1/dlp/policies` | dlp_admin | 6.1 |
| POST | `/v1/dlp/policies` | dlp_admin | 6.1 |
| GET | `/v1/dlp/policies/{name}` | dlp_admin | 6.1 |
| PUT | `/v1/dlp/policies/{name}` | dlp_admin | 6.1 |
| DELETE | `/v1/dlp/policies/{name}` | dlp_admin | 6.1 |
| GET | `/v1/dlp/findings` | dlp_admin | 6.2 |
| POST | `/v1/dlp/findings` | dlp_admin | 6.2 (scanner ingest) |
| GET | `/v1/residency/rules` | residency | 6.3 |
| POST | `/v1/residency/rules` | residency | 6.3 |
| GET | `/v1/residency/rules/{rule_id}` | residency | 6.3 |
| PUT | `/v1/residency/rules/{rule_id}` | residency | 6.3 |
| DELETE | `/v1/residency/rules/{rule_id}` | residency | 6.3 |
| GET | `/v1/quarantine` | quarantine | 6.4 |
| POST | `/v1/quarantine` | quarantine | 6.4 (ingest) |
| GET | `/v1/quarantine/{entry_id}` | quarantine | 6.4 |
| POST | `/v1/quarantine/{entry_id}:release` | quarantine | 6.4 |
| POST | `/v1/quarantine/{entry_id}:purge` | quarantine | 6.4 |
| GET | `/v1/alerts` | alerts | 7.6 |
| GET | `/v1/alerts/active` | alerts | 1.3, 7.5 |
| GET | `/v1/alerts/{fingerprint}` | alerts | 7.5 |
| GET | `/v1/waves` | waves | 1.3, 8.1 |
| GET | `/v1/waves/{graduation_id}` | waves | 8.2 |
| POST | `/v1/waves/{graduation_id}:graduate` | aliases | 8.3 |
| POST | `/v1/waves/{graduation_id}:reject` | aliases | 8.3 |
| POST | `/v1/waves/{graduation_id}:rollback` | aliases | 8.3 |
| POST | `/v1/graduation/propose` | graduation | 8.3 |
| POST | `/v1/graduation/{graduation_id}/apply` | graduation | 8.3 |
| POST | `/v1/graduation/{graduation_id}/rollback` | graduation | 8.3 |
| POST | `/v1/graduation/{graduation_id}/reject` | graduation | 8.3 |
| GET | `/v1/graduation/latest/{package}/{capability}` | graduation | 8.2 |
| GET | `/v1/graduation/by-package/{package}` | graduation | 8.2 |
| GET | `/v1/mcp/servers` | mcp_admin | 9.1 |
| POST | `/v1/mcp/servers` | mcp_admin | 9.1 |
| DELETE | `/v1/mcp/servers/{server_id}` | mcp_admin | 9.1 |
| GET | `/v1/mcp/tools` | mcp_admin | 9.2 |
| GET | `/v1/mcp/invocations` | mcp_admin | 9.3 |
| GET | `/v1/mcp/policies` | mcp_admin | 9.4 |
| GET | `/v1/traces` | traces | 3.2, 10.1 |
| GET | `/v1/traces/{trace_id}` | traces | 10.2 |
| GET | `/v1/settings` | settings | 11.3 |
| GET | `/v1/settings/{scope}/{key}` | settings | 11.3 |
| PUT | `/v1/settings/{scope}/{key}` | settings | 11.3 |
| DELETE | `/v1/settings/{scope}/{key}` | settings | 11.3 |
| GET | `/v1/system/version` | system | 1.1, 11.4 |
| GET | `/v1/system/doctor` | system | 11.4 |
| GET | `/v1/search` | search | 1.4 |
| POST | `/v1/pats` | pat | 1.5 |
| GET | `/v1/pats` | pat | 1.5 |
| GET | `/v1/pats/{pat_id}` | pat | 1.5 |
| POST | `/v1/pats/{pat_id}:revoke` | pat | 1.5 |

---

## Gap table — pages that depend on unshipped endpoints

| Page | Missing endpoint(s) | Tracked in |
|---|---|---|
| 3.6 Schedule editor | `GET/PUT /v1/connectors/{id}/schedule` | Phase 5.5 follow-up |
| 4.3 Schema registry browser + diff | `/v1/schemas`, `/v1/schemas/{subject}/versions`, `/v1/schemas/{subject}/compatibility` | Phase 5.5 (`schema-registry-proxy`) |
| 5.4 Approvals inbox (dedicated) | `/v1/approvals`, `/v1/approvals/{id}:decide` | Phase 5.5 (`approvals` router) |
| 7.1–7.3 DLQ browser / detail / replay | `/v1/dlq`, `/v1/dlq/{id}`, `/v1/dlq:replay` | Phase 5.5 (`dlq-replay`) |
| 9.4 MCP policy CRUD | `POST/PUT/DELETE /v1/mcp/policies` | Phase 5.5 (`northbound-mcp`) |
| 12.2 Webhook subscriptions | `/v1/subscriptions` | Phase 5.5 backlog |

Do **not** ship these pages against stubbed / mocked endpoints; wait
for the routers to land and add them to the cross-reference above.

---

## Suggested build order

1. **Shell + auth** (1.1, 1.2, 1.5) — needed by every other page.
2. **Home** (1.3) — validates end-to-end token, tenant, and 4
   read-only endpoints.
3. **Connectors** (2.4, 2.5, 2.3) — core operator surface.
4. **Runs** (3.1, 3.2) — with SSE, proves streaming works.
5. **Reliability** (7.5 alerts, 7.4 health) — day-1 monitoring; wait
   on DLQ until Phase 5.5.
6. **Security** (5.6 audit, 5.1 secrets) — enables compliance sign-off.
7. **Everything else** in the order dictated by user need; DLP,
   residency, quarantine, MCP, and admin can land in parallel behind
   feature flags.

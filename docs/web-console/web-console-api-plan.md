# Web Console API Build Plan

> Companion to `docs/web-console/Web_page.md`. That file lists the pages the console
> must render; this file lists the **REST endpoints** that must exist
> behind each page, marks which ones are already shipped, and lays out
> the phased delivery to close the gap.

The console never talks to services directly. All traffic goes through
a single tenant-scoped gateway (`control-plane-api`) which fans out to
the four planes (control, runtime, schema/data, northbound). Endpoints
that already live on satellite services (approvals, dlq-replay, dlp,
schema-registry-proxy, northbound-webhooks) are surfaced under the
gateway's `/v1/*` prefix via reverse-proxy routes so the console has one
base URL, one auth story, one OpenAPI file.

---

## 1. Design invariants

1. **One base URL, one OpenAPI.** The console consumes `GET /v1/openapi.json`
   from `control-plane-api`. Satellite service routes are re-exported
   from the gateway (either mounted or proxied) so the SPA never learns
   internal DNS names.
2. **All paths under `/v1/`.** Version bumps require a new prefix. No
   unversioned routes on the console-facing surface.
3. **Tenant scoping.** Every route reads a `tenant` claim from the OIDC
   bearer token; row-level filters use that claim by default. The
   `?tenant=` query param is only honoured for `admin` / `platform`
   roles.
4. **Problem+JSON.** Every non-2xx response is
   `application/problem+json` (RFC 7807). `control-plane-api` already
   installs `install_problem_detail_handler`; satellite services adopt
   the same handler in Phase A below.
5. **Cursor pagination, not offset.** All list endpoints return
   `{items, next_cursor}` (matches the shipped `/v1/audit`).
6. **Server-sent events for live views.** Run detail, DLQ replay
   progress, alert stream — all `text/event-stream` from the same host
   the JSON APIs live on. No separate websocket gateway.
7. **Auth is uniform.** OIDC bearer + optional `X-Idempotency-Key` on
   every POST that mutates a run/dispatch (already required by
   `northbound-rest`).
8. **RBAC roles.** `viewer`, `operator`, `approver`, `admin`,
   `security`, `platform` — as listed in `docs/web-console/Web_page.md`. The gate
   is enforced by `cf-authz` at the router boundary (Phase A adds the
   `require_role(...)` dep to every mutating endpoint).

---

## 2. What already exists

Grep of every `@router.*` / `@app.*` decorator across `services/*` gives
this shipped surface (verbatim path fragments, grouped by service):

### control-plane-api (`services/control-plane-api`)

| Method | Path | Router |
|---|---|---|
| POST | `/v1/tenants` | `tenants` |
| GET | `/v1/tenants` | `tenants` |
| GET | `/v1/tenants/{tenant_id}` | `tenants` |
| POST | `/v1/rbac/roles` | `rbac` |
| GET | `/v1/rbac/roles` | `rbac` |
| POST | `/v1/rbac/bindings` | `rbac` |
| GET | `/v1/rbac/bindings` | `rbac` |
| POST | `/v1/packages` (JSON + multipart) | `packages` |
| GET | `/v1/packages` | `packages` |
| GET | `/v1/packages/{name}/versions` | `packages` |
| GET | `/v1/packages/{name}/versions/{version}` | `packages` |
| POST | `/v1/packages/{name}/versions/{version}/lifecycle` | `packages` |
| POST | `/v1/secrets/refs` | `secrets` |
| GET | `/v1/secrets/refs` | `secrets` |
| POST | `/v1/policies/evaluate` | `policies` |
| PUT/GET/DELETE | `/v1/policies/bundles/{name}` | `policies` |
| GET | `/v1/policies/bundles` | `policies` |
| PUT/GET/DELETE | `/v1/tenants/{tenant_id}/quota[/…]` | `quotas` |
| GET | `/v1/audit` | `audit` |
| POST | `/v1/graduation/propose` | `graduation` |
| POST | `/v1/graduation/{id}/apply` | `graduation` |
| POST | `/v1/graduation/{id}/reject` | `graduation` |
| GET | `/v1/graduation/latest/{package}/{capability}` | `graduation` |
| GET | `/v1/graduation/by-package/{package}` | `graduation` |
| GET | `/healthz`, `/readyz` | meta |

### northbound-rest

| Method | Path |
|---|---|
| POST | `/v1/connections/{connection_id}/actions/{capability}` |
| GET | `/v1/runs/{run_id}` |

### approvals

| Method | Path |
|---|---|
| POST | `/v1/approvals` |
| GET | `/v1/approvals/{request_id}` |
| GET | `/v1/approvals/{request_id}/decision` |
| POST | `/v1/approvals/{request_id}/decision` |
| POST | `/v1/approvals/_sweep` |
| GET | `/v1/approvals/health` |

### dlq-replay

| Method | Path |
|---|---|
| GET | `/v1/dlq` |
| GET | `/v1/dlq/{id}` |
| POST | `/v1/dlq/{id}/replay` |
| POST | `/v1/dlq/{id}/discard` |
| GET | `/v1/dlq/stats` |
| GET | `/v1/dlq/healthz` |

### dlp

| Method | Path |
|---|---|
| POST | `/v1/scan` |
| GET | `/healthz`, `/readyz` |

### schema-registry-proxy

| Method | Path |
|---|---|
| GET/POST | `/v1/subjects[/{subject}/versions[/{version}]]` |
| GET/PUT | `/v1/subjects/{subject}/config` |
| GET | `/v1/subjects/{subject}/compatibility/{version}` |

### northbound-webhooks

| Method | Path |
|---|---|
| POST/GET | `/v1/webhooks/subscriptions` |
| GET/DELETE | `/v1/webhooks/subscriptions/{id}` |
| GET | `/v1/webhooks/dead-letter` |
| GET | `/v1/webhooks/health` |

### northbound-mcp

| Method | Path |
|---|---|
| POST | `/mcp` (JSON-RPC 2.0 tool plane) |
| GET | `/v1/mcp/healthz` |

### northbound-events

| Method | Path |
|---|---|
| POST | `/v1/events/publish` |
| GET | `/v1/events/health` |

### policy-plane

| Method | Path |
|---|---|
| POST | `/v1/authz/check` (OpenFGA / ReBAC check) |
| POST | `/v1/policy/evaluate` (OPA / Rego) |


---

## 3. Gap analysis: Web_page.md → shipped endpoints

Legend: **SHIPPED** = route already exists (possibly under a different
prefix — see “Aliases” column); **PROXY** = route exists on a satellite
service, needs a gateway mount only; **NEW** = must be built.

### §1 Foundation

| Web_page.md endpoint | Status | Aliases / notes |
|---|---|---|
| `GET /v1/tenants`, `/v1/tenants/{id}` | SHIPPED | `control-plane-api/routers/tenants.py`. |
| `/v1/search?q=` | NEW | Cross-index (connectors, runs, datasets, secret-refs). Backed by a new `search` router that fans out to the repositories. Phase C. |
| `GET/POST /v1/me/tokens` | NEW | Personal access tokens. Requires a new `pat` table + `cf-auth` PAT verifier. Phase B. |
| `GET /v1/alerts/active`, `GET /v1/alerts?since=` | NEW | Thin proxy in front of Alertmanager (`/api/v2/alerts`). Phase C. |
| `GET /v1/waves/current` (overview widget) | NEW | Aggregate over `graduation.list_for_package` per active package. Phase C helper on top of shipped `/v1/graduation/*`. |

### §2 Connector catalog & instances

The console distinguishes **connector types** (the manifest catalog =
package versions in the registry) from **connector instances** (a
tenant-scoped configured connection). The framework today has
`ConnectorPackage` (types) but no `ConnectorInstance` (yet).

| Web_page.md endpoint | Status | Aliases / notes |
|---|---|---|
| `GET /v1/connector-types`, `/v1/connector-types/{name}` | ALIAS → SHIPPED | Existing `/v1/packages`, `/v1/packages/{name}/versions/{latest}`. Add a thin projection that hides internal wheel/signature fields and adds capability badges. Phase B. |
| `POST /v1/connectors` | NEW | Create instance. Body: `{tenant_id, connector_type, config, secret_refs, schedule?}`. Stored in new `connector_instance` table. Phase B. |
| `POST /v1/connectors/{id}:validate` | NEW | Runs the connector's `validate()` via the scheduler (no side-effects). Phase B. |
| `GET /v1/connectors?tenant=…` | NEW | List instances. Phase B. |
| `GET /v1/connectors/{id}` | NEW | Overview + status. Phase B. |
| `PATCH /v1/connectors/{id}` | NEW | Config edit → `validate` + version bump. Phase B. |
| `POST /v1/connectors/{id}:upgrade` | NEW | Wraps `ConnectorPlugin.upgrade()` via the runtime. Phase B. |
| `POST /v1/connectors/{id}:teardown` | NEW | Drain + delete. Phase B. |
| `POST /v1/connectors/{id}:plan` | NEW | Runs `plan()` on the runtime, returns partitions. Phase B. |
| `POST /v1/connectors/{id}:execute` | ALIAS | Same semantics as northbound-rest `POST /v1/connections/{id}/actions/{cap}` — rename the path or mount it under `/v1/connectors/{id}:execute` for console ergonomics. Phase A (gateway route). |
| `POST /v1/connectors/{id}:discover` | NEW | Runs `discover()` — returns dataset tree. Phase B. |
| `GET /v1/connectors/{id}/health` | ALIAS | Wrap `ConnectorPlugin.health()` behind a REST call. Phase B. |
| `GET /v1/connectors/{id}/checkpoints` | NEW | Reads from the checkpoint store the runtime writes to. Phase B. |
| `GET/PUT /v1/connectors/{id}/schedule` | NEW | Cron/interval/event trigger. Phase C. |

### §3 Runs, plans, execution

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/runs?...` | NEW | List across all runs. Backing `RunRegistry` on `northbound-rest` today only exposes single-run lookup; add `list(tenant, connector, status, since, limit, cursor)`. Phase B. |
| `GET /v1/runs/{id}` | SHIPPED | `northbound-rest`. Mount under gateway. Phase A. |
| `GET /v1/runs/{id}/events` | NEW | SSE stream of `run_started`, `plan_ready`, `checkpoint`, `record_ok`, `record_dlq`, `run_finished`. Phase B. |

### §4 Discovery & schema

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `POST /v1/connectors/{id}:discover` | (see §2) |  |
| `GET /v1/schemas`, `/v1/schemas/{subject}/versions` | ALIAS → SHIPPED | `schema-registry-proxy` `/v1/subjects/*`. Mount under `/v1/schemas/*`. Phase A. |
| `POST /v1/schemas/{subject}/compatibility` | SHIPPED | `GET /v1/subjects/{subject}/compatibility/{version}` — add a companion POST for candidate diffs. Phase B. |
| `GET /v1/lineage?dataset=` | NEW | Requires a lineage store (OpenLineage events + resolver). Phase D (later). |

### §5 Security, secrets, access

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/secret-refs` | ALIAS → SHIPPED | `/v1/secrets/refs`. Path alias only. Phase A. |
| `GET /v1/secret-refs/{id}/rotation` | NEW | Requires Vault lease introspection (`sys/leases/lookup`). Phase C. |
| `GET/POST /v1/rbac/roles`, `/v1/rbac/bindings` | SHIPPED | Add PATCH/DELETE. Phase B. |
| `GET /v1/approvals?state=…`, `POST /v1/approvals/{id}:decide` | ALIAS → SHIPPED | List needs to be added to `approvals` service (`?state=pending|decided`); decide already exists as `POST /v1/approvals/{id}/decision`. Phase A + tiny Phase B PR to add the list-with-filter. |
| `GET /v1/audit` | SHIPPED | Already cursor-paginated. |

### §6 DLP & residency

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET/POST /v1/dlp/policies` | NEW | Persist named DLP profiles server-side. Today profiles are baked into `services/dlp` at boot; add a `DlpProfileStore` with CRUD. Phase C. |
| `GET /v1/dlp/findings?...` | NEW | Requires a findings store the DLP service writes to on every `Action.REDACT`/`REFUSE`. Phase C. |
| `GET/POST /v1/residency/rules` | NEW | Piggybacks on `ConnectorPackage.residency` today (declarative only). Adds runtime overrides. Phase D. |
| `GET /v1/dlp/quarantine` | NEW | Quarantine bucket browser. Phase D. |

### §7 Reliability — DLQ, replay, health

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/dlq?...` | SHIPPED | dlq-replay. Alias only. Phase A. |
| `GET /v1/dlq/{id}` | SHIPPED | dlq-replay. |
| `POST /v1/dlq:replay` (bulk / filter) | NEW | Existing endpoint is per-id; add bulk with `{filter, limit, rate_limit_per_sec}` and progress SSE. Phase B. |
| `GET /v1/connectors/{id}/health` | (see §2) | |
| `GET /v1/alerts/active` / `GET /v1/alerts?since=` | NEW | Alertmanager proxy. Phase C. |

### §8 Wave graduation

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/waves` | NEW | Aggregate over `graduation_store.list_for` across all packages + populate cohort membership from the ring roster. Phase B. |
| `GET /v1/waves/{id}` | NEW | Same store, one wave. Phase B. |
| `POST /v1/waves/{id}:graduate` | ALIAS → SHIPPED | Existing `/v1/graduation/{id}/apply`. Console-friendly alias. Phase A. |
| `POST /v1/waves/{id}:rollback` | NEW | Needs a `rollback` transition on the graduation state machine (currently only APPROVED/REJECTED are terminal). Phase C. |

### §9 Northbound MCP

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/mcp/servers` | NEW | Lightweight registry of running MCP instances. Phase C. |
| `GET /v1/mcp/tools?server=` | NEW | Wraps MCP `tools/list` on each registered server. Phase C. |
| `GET /v1/mcp/invocations?since=` | NEW | Backed by the audit sink `northbound-mcp` already writes to. Add a filtered list endpoint. Phase C. |
| `GET/POST /v1/mcp/policies` | NEW | Which client identity → which tools. Backed by `policy-plane` OpenFGA store. Phase C. |

### §10 Observability

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| Grafana embed | External | No API work; SSO iframe. |
| `GET /v1/traces?run=` | NEW | Thin proxy to Tempo/Jaeger keyed by `run_id`. Phase C. |
| Runbook index | Static | `tools.build_docs.runbook_index` already writes it. |

### §11 Admin / platform

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET/POST /v1/tenants` | SHIPPED | Add PATCH (suspend, quotas) — Phase B. |
| `GET/POST /v1/flags` | NEW | Per-tenant feature flags. Simple KV table + endpoint. Phase B. |
| `GET/PUT /v1/settings` | NEW | Global config: SMTP, OIDC, Vault, NATS. Phase C. |
| `GET /v1/system/version`, `/v1/system/doctor` | NEW | The doctor route is the HTTP twin of `cf doctor` (Phase 16). Phase B. |
| `GET /v1/templates` | NEW | Static list of cookiecutter templates. Trivial — Phase A. |

### §12 Developer experience

| Web_page.md endpoint | Status | Notes |
|---|---|---|
| `GET /v1/openapi.json` | FREE | FastAPI generates it. Ensure it aggregates satellite routes (see §4 below). Phase A. |
| `GET/POST /v1/subscriptions` | ALIAS → SHIPPED | `northbound-webhooks` `/v1/webhooks/subscriptions`. Phase A. |
| SDK / CLI download | Static | Nothing to build. |


---

## 4. Gateway strategy

`control-plane-api` becomes the single console-facing gateway. Two
options for surfacing satellite routes:

1. **Path proxy (chosen for Phase A).** A tiny reverse-proxy router
   (`services/control-plane-api/src/control_plane_api/routers/proxy.py`)
   forwards to satellite services via `httpx.AsyncClient`. Config in
   `Settings`:

   ```python
   proxy_targets = {
       "/v1/dlq":            settings.dlq_replay_url,
       "/v1/approvals":      settings.approvals_url,
       "/v1/schemas":        settings.schema_proxy_url,  # rewrite -> /v1/subjects
       "/v1/subscriptions":  settings.webhooks_url,      # rewrite -> /v1/webhooks/subscriptions
       "/v1/scan":           settings.dlp_url,
   }
   ```

   Rewrites are declarative; the proxy attaches the caller's tenant
   claim in a signed `X-CF-Tenant` header so downstream services do
   not need to re-verify the JWT.

2. **In-process mount (Phase D).** Consolidate satellite services into
   ASGI mounts under the same process. Better latency, worse blast
   radius. Deferred until the router set is stable.

Every proxied path is added to the shipped OpenAPI schema by
registering an `openapi_extra` stub in the proxy router — the console's
generated client sees a unified spec.

---

## 5. Phased delivery

**Phase A — Gateway + aliases + auth. (1–2 weeks, 1 commit per slice.)**

Deliverables:
- `routers/proxy.py` + `Settings` wiring for the six proxy targets
  above.
- Path aliases: `/v1/secret-refs` → `/v1/secrets/refs`,
  `/v1/connectors/{id}:execute` → `/v1/connections/{id}/actions/{cap}`,
  `/v1/waves/{id}:graduate` → `/v1/graduation/{id}/apply`.
- `require_role(...)` dep from `cf-authz` on every mutating route.
- `install_problem_detail_handler` copied into approvals, dlq-replay,
  dlp, schema-registry-proxy, northbound-webhooks so error shapes
  match the gateway.
- `/v1/openapi.json` returns the aggregate spec (proxy stubs + local
  routes).
- `GET /v1/templates` (static list from `tools/cf/src/cf_cli/_templates`).

Exit test: schemathesis run against the gateway's `/v1/openapi.json`
passes for every SHIPPED and ALIAS row above.

**Phase B — Connector-instance CRUD, runs, health. (3–4 weeks.)**

Deliverables:
- New Alembic migration for `connector_instance`, `run`, `checkpoint`,
  `pat`, `feature_flag` tables (all tenant-scoped).
- `routers/connectors.py`: instance CRUD, validate/plan/discover/
  execute/upgrade/teardown, health, checkpoints.
- `routers/runs.py`: list + detail + `/events` SSE stream.
- `routers/waves.py`: aggregate views over the existing graduation
  store + ring roster.
- `routers/system.py`: `/v1/system/version`, `/v1/system/doctor`
  (reuses `cf doctor` clause library).
- `routers/pat.py`: personal access tokens (issue/list/revoke).
- Extend `approvals` service with `?state=pending|decided` on the list
  endpoint and add `GET /v1/approvals` (list, not just per-id).
- Extend `dlq-replay` with `POST /v1/dlq:replay` bulk + SSE progress.

Exit test: MVP subset (§ “Minimum viable console” in Web_page.md)
end-to-end passes: create tenant → publish connector-type → create
connector-instance → dispatch action → poll run → poison record →
DLQ browse → replay → approval → audit shows every step.

**Phase C — Alerts, MCP admin, secrets rotation, DLP policies. (3 weeks.)**

Deliverables:
- `routers/alerts.py`: Alertmanager v2 proxy.
- `routers/mcp_admin.py`: server registry + tool list + invocation log
  reader.
- `routers/secret_rotation.py`: Vault lease introspection.
- `routers/dlp_admin.py`: profile CRUD + findings list (add findings
  store to `services/dlp`).
- `routers/settings.py`: global config.
- `routers/search.py`: cross-index quick search.
- `POST /v1/waves/{id}:rollback` — extends the graduation state
  machine with a reversible ROLLED_BACK terminal.
- `routers/traces.py`: Tempo/Jaeger proxy keyed by `run_id`.

**Phase D — Residency, lineage, quarantine, in-process mount. (LANDED.)**

Deliverables:
- `routers/residency.py`: overlay store for residency rules the
  scheduler intersects with the manifest's declared regions at
  dispatch (in-memory today; `residency_rule` table is Phase
  D-durable).
- `routers/lineage.py` + in-process `LineageCollector`: ingests
  OpenLineage-shaped events (`POST /v1/lineage/events`) and answers
  one-hop upstream/downstream queries (`GET /v1/lineage?dataset=`,
  `GET /v1/lineage/dataset/{ns}/{name}`, `GET /v1/lineage/run/{id}`).
- `routers/quarantine.py`: bounded, digest-idempotent quarantine
  bucket with `release` / `purge` transitions and audit fan-out.

Deferred to a follow-up:
- Durable `residency_rule` + `quarantine_entry` tables.
- In-process mount consolidation (see §4 above).
- Deep (multi-hop) lineage traversal.

---

## 6. Cross-cutting workstreams (run in parallel with A–C)

- **`cf-auth` PAT support.** New verifier that accepts PATs in addition
  to OIDC JWTs; PATs are minted with an explicit scope subset.
- **`cf-authz` role gates.** Every router adds
  `Depends(require_role("operator"))` (or stricter) on POST/PUT/DELETE.
  A conformance test enumerates routes and asserts no mutation is
  ungated.
- **OpenAPI hygiene.** A pytest that loads `/v1/openapi.json` and
  asserts every route has an `operationId`, a `tags` entry, a
  `Problem` response for 4xx/5xx, and a documented `security` block.
- **Contract fuzzing.** `schemathesis run --checks=all` in CI against
  the gateway; runs on every PR that touches `services/control-plane-api`
  or a proxied satellite.
- **Observability.** Every new route emits
  `cf_http_requests_total{route, method, code}` and a
  `cf_http_request_duration_seconds` histogram (already installed by
  `cf-telemetry.install_asgi_middleware`).

---

## 7. Open questions to resolve before Phase B

1. **Connector-instance model.** Where does the row live — new
   `connector_instance` table in `control-plane-api`, or a separate
   `instances` service? Recommendation: same DB as the package
   registry, referenced by FK, one migration.
2. **Runs store.** `northbound-rest.RunRegistry` is in-memory today.
   Promote to Postgres in Phase B, or hydrate from a new Kafka/NATS
   `cf.runs.*` topic consumer? Recommendation: Postgres (matches the
   at-least-once + idempotent-sinks decision).
3. **SSE vs. websockets.** SSE keeps the surface HTTP-native; a
   long-poll fallback lives one endpoint away. Recommendation: SSE
   only, no websockets.
4. **Waves numeric id vs. package/capability tuple.** Web_page.md uses
   `/v1/waves/{id}`; the shipped graduation model keys by
   `(package, capability, version, target_wave)`. Recommendation:
   `id` on the wire is a synthetic string
   `wave-<n>` or `pkg:{package}:cap:{capability}:wave:{n}` so the
   console can round-trip a single opaque id.
5. **PAT storage.** Hash-only, never plaintext; return once on issue.
6. **Proxy vs. mount trade-off.** Start with proxy; revisit after
   Phase C when the surface has stabilised.

---

## 8. Deliverable checklist per phase (for the roadmap)

| Phase | New routers | New DB tables | New services | Contract tests |
|---|---|---|---|---|
| A | `proxy`, `templates` | — | — | schemathesis on aliases |
| B | `connectors`, `runs`, `waves`, `system`, `pat` | `connector_instance`, `run`, `checkpoint`, `pat`, `feature_flag` | — | MVP e2e (create → run → dlq → replay → approve → audit) |
| C | `alerts`, `mcp_admin`, `secret_rotation`, `dlp_admin`, `settings`, `search`, `traces` | `dlp_profile`, `dlp_finding`, `mcp_server`, `settings_kv` | — | Grafana/Alertmanager fake in `deploy/` |
| D | `residency`, `lineage`, `quarantine` | `residency_rule`, `quarantine_entry` | Lineage collector | Full page coverage |

---

## 9. Non-goals

- We do NOT build a new gateway framework — FastAPI is enough.
- We do NOT introduce a GraphQL layer. Every page is achievable with
  the REST surface above; adding GraphQL doubles the maintenance
  burden without a page needing it.
- We do NOT let the console talk to Kafka/NATS/Vault directly.
  Everything flows through `/v1/*`.
- We do NOT ship websockets. SSE + short polls cover every live view
  Web_page.md calls out.

---

## 10. First PR (concrete starting point)

If reviewers approve this plan, the first PR is Phase A slice 1:

1. `services/control-plane-api/src/control_plane_api/routers/proxy.py`
   — declarative table of `(local_prefix, upstream_url, path_rewrite)`
   entries + a single `httpx.AsyncClient` streaming forwarder.
2. Register it in `app.py` after the local routers so local paths
   win on collision.
3. Add path aliases (`/v1/secret-refs`, `/v1/connectors/{id}:execute`,
   `/v1/waves/{id}:graduate`) as thin re-routes in the existing
   routers.
4. Copy the problem-detail handler into every satellite `create_app`.
5. Add a `test_proxy_smoke.py` that boots the gateway with fake
   satellite ASGI apps in-process and asserts every proxied path
   returns the satellite's response verbatim.

That PR is small (≈400 lines), fully reviewable, and unblocks every
subsequent piece of Phase B.


---

## 11. Frontend wiring plan (SPA → gateway)

> Companion to §1–§10 above (which spec the **backend** surface) and to
> `docs/web-console/web-console-pages.md` (which specs the **pages**). This section
> is the concrete plan for the `web-console/` SPA: how we replace the
> current mock-data scaffold with real, typed calls to the shipped
> `/v1/*` endpoints, page by page, all 48 pages, MVP first.
>
> Ground truth of "what's real":
>
> - `web-console/src/lib/mock-data.ts` — every route imports from here
>   today; no HTTP, no env config, no auth headers.
> - `web-console/src/routes/*.tsx` — 18 route files exist. 9 correspond
>   to the Option B MVP loop; the rest are template leftovers that
>   ship as "Coming soon" stubs.
> - Backend surface — the endpoint-to-page cross-reference table in
>   `docs/web-console/web-console-pages.md` is byte-exact against
>   `services/control-plane-api/src/control_plane_api/routers/`.

### 11.1 Three-layer approach

We land the frontend integration in three layers so each layer is
reviewable on its own and unblocks the next.

| Layer | Scope | Files touched | Ships as |
|---|---|---|---|
| **L1 — Plumbing** | HTTP client, zod schemas, react-query hooks, provider mount, env template | 5 new files, 1 edit to `__root.tsx`, 1 `.env.example` | 1 commit — no visible UI change |
| **L2 — Page wiring** | Swap `mock-data.ts` imports for real hooks, page by page, with loading/error/empty states | 18 route files (9 MVP now, 9 later or stubbed) | 1 commit per section (12 commits max), or 1 mega-commit per Option B / non-MVP batch |
| **L3 — Cleanup** | Delete `mock-data.ts`, add Playwright smoke against a running control-plane, wire RBAC-driven action hiding | ~3 files | 1 commit |

The MVP loop (Option B, 9 pages) lands entirely in L1 + the first L2
batch. Everything else is stubbed with a "Coming soon" panel behind
the same navigation shell so deep links don't 404.

### 11.2 Layer 1 — plumbing (one-time)

Five files. No page changes. Ships as a single reviewable commit.

**A. `web-console/src/lib/api/client.ts`** — thin `fetch` wrapper.

- Reads `import.meta.env.VITE_API_BASE_URL` (default
  `http://localhost:8080` for local dev against a running
  `control-plane-api`).
- Attaches `Authorization: Bearer <token>` from an in-memory auth
  store (Zustand or React context; **never** `localStorage`, per
  `web-console-pages.md` §1.1).
- Attaches `X-CF-Tenant: <tenant_id>` from the tenant switcher store
  (§1.2). The gateway will fall back to the JWT `tid` claim if the
  header is absent, so the header is redundant for correctness but
  useful for observability.
- Attaches `X-Idempotency-Key: <uuid>` on every non-GET request
  (northbound-rest requires it on run/dispatch mutations; harmless
  everywhere else).
- Parses `application/problem+json` (RFC 7807) responses into a typed
  `ProblemDetail` object and throws an `ApiError` carrying `status`,
  `type`, `title`, `detail`, `instance`. The UI matches on `type` for
  programmatic handling and renders `title` + `detail` for humans.
- One helper per verb: `get<T>(path, params?)`, `post<T>(path, body?)`,
  `patch<T>(path, body?)`, `put<T>(path, body?)`, `del<T>(path)`.
- Cursor-pagination helper: `getPage<T>(path, {cursor?, limit?}) →
  {items: T[], next_cursor: string | null}`.
- SSE helper: `subscribe(path, onEvent, onError) → () => void`. Wraps
  `EventSource`; used by run detail (§3.2) and (later) DLQ replay
  progress.

**B. `web-console/src/lib/api/schemas.ts`** — zod contracts.

One schema per response type the SPA consumes. Names match the
control-plane Pydantic models 1:1 so the boundary is unambiguous:

- `TenantOut`, `TenantListResponse`
- `ConnectorPackageOut`, `PackageVersionOut`
- `ConnectorInstanceOut`, `ConnectorInstanceListResponse`
- `RunOut`, `RunListResponse`, `RunEvent` (SSE frame)
- `AuditEventOut`, `AuditListResponse`
- `AlertOut`, `AlertActiveOut`
- `WaveOut`, `GraduationOut`
- `SecretRefOut`, `RotationStatusOut`
- `RoleOut`, `RoleBindingOut`
- `DLPPolicyOut`, `DLPFindingOut`
- `ResidencyRuleOut`, `QuarantineEntryOut`
- `MCPServerOut`, `MCPToolOut`, `MCPInvocationOut`, `MCPPolicyOut`
- `TraceOut`, `TraceDetailOut`
- `SettingOut`, `SystemVersionOut`, `DoctorReportOut`
- `SearchHitOut`
- `PATOut`, `PATIssued`
- `ProblemDetail`

Each schema is a `.parse` boundary; a bad payload is a bug in the API
or a version skew and must fail loudly, not silently render `undefined`.

**C. `web-console/src/lib/api/hooks.ts`** — one `useX` per endpoint.

TanStack Query wrappers. The naming convention is `useX` for queries,
`useDoX` for mutations. Cache keys are stable tuples so invalidation
is precise.

Queries (read):

- `useSystemVersion()`, `useDoctor()`
- `useTenants()`, `useTenant(id)`
- `useConnectors(filter)`, `useConnector(id)`, `useConnectorHealth(id)`, `useConnectorCheckpoints(id)`
- `usePackages()`, `usePackageVersions(name)`, `usePackageVersion(name, version)`
- `useTemplates()`
- `useRuns(filter)`, `useRun(id)`, `useRunEvents(id)` *(SSE — returns a subscription helper, not a query)*
- `useAlerts(filter)`, `useAlertsActive()`, `useAlert(fingerprint)`
- `useWaves()`, `useWave(id)`
- `useSecretRefs()`, `useSecretRotation(id)`
- `useRoles()`, `useBindings()`
- `useAudit(filter)`
- `useDLPPolicies()`, `useDLPFindings(filter)`
- `useResidencyRules()`
- `useQuarantine(filter)`, `useQuarantineEntry(id)`
- `useMCPServers()`, `useMCPTools(server?)`, `useMCPInvocations(filter)`, `useMCPPolicies()`
- `useTraces(filter)`, `useTrace(id)`
- `useSettings()`, `useSetting(scope, key)`
- `useSearch(q, kind?)` — command palette
- `usePATs()`, `usePAT(id)`
- `useLineage(dataset)`, `useLineageDataset(ns, name)`, `useLineageRun(runId)`
- `useGraduationLatest(pkg, cap)`, `useGraduationByPackage(pkg)`
- `usePolicyBundles()`, `usePolicyBundle(name)`

Mutations (write):

- `useCreateConnector`, `usePatchConnector`, `useDeleteConnector`
- `useValidateConnector`, `useDiscoverConnector`, `usePlanConnector`,
  `useExecuteConnector`, `useUpgradeConnector`, `useTeardownConnector`
- `useCreateSecretRef`
- `useCreateRole`, `useCreateBinding`
- `useCreatePAT`, `useRevokePAT`
- `useCreateTenant`
- `useSetQuota`, `useClearQuota`, `useSetQuotaOverride`, `useClearQuotaOverride`
- `useSetSetting`, `useDeleteSetting`
- `useCreateDLPPolicy`, `useUpdateDLPPolicy`, `useDeleteDLPPolicy`
- `useCreateResidencyRule`, `useUpdateResidencyRule`, `useDeleteResidencyRule`
- `useReleaseQuarantine`, `usePurgeQuarantine`
- `useProposeGraduation`, `useApplyGraduation`, `useRejectGraduation`, `useRollbackGraduation`
- `useRegisterMCPServer`, `useDeregisterMCPServer`
- `usePublishPackage`, `useLifecyclePackage`
- `useEvaluatePolicy`, `useUpsertPolicyBundle`, `useDeletePolicyBundle`
- `usePolicyDecideApproval` *(interim, per §5.4 of pages.md — until dedicated approvals router lands)*

Every mutation invalidates the read caches it affects (e.g.
`useCreateConnector` invalidates `["connectors"]` and
`["audit"]`), so lists refresh without manual `refetch()`.

**D. `web-console/src/routes/__root.tsx`** — mount `QueryClientProvider`.

Wrap `<Outlet />` with a `QueryClientProvider` whose client is
constructed once at module scope with sensible defaults:
`staleTime: 15s`, `retry: (n, err) => n < 2 && err.status >= 500`,
`refetchOnWindowFocus: false`. Also mount a lightweight
`AuthProvider` (in-memory token store) and `TenantProvider` here so
`client.ts` can read from them via a subscribe API without prop
drilling.

**E. `web-console/.env.example`** — checked-in template.

```
# Base URL of control-plane-api (single origin for all /v1/* routes).
VITE_API_BASE_URL=http://localhost:8080

# Optional: OIDC dev shortcut. In production the token comes from the
# SSO redirect callback and is never persisted.
VITE_DEV_BEARER=
```

Add `.env.local` to `.gitignore` if not already present.

**Exit criteria for L1:** `pnpm typecheck` and `pnpm build` pass;
opening any page still renders (mock data is still imported by every
route); no functional change yet. This is the "load-bearing scaffold"
commit.


### 11.3 Layer 2 — page-by-page wiring (all 48 pages)

Legend for the **Status** column:

- **MVP** — one of the 9 Option B pages; ships in the first L2 batch.
- **Post-MVP** — endpoints exist and are shipped; page can be built any time after the MVP loop.
- **Blocked-5.5** — page depends on a router that lands in Phase 5.5
  (`approvals`, `dlq-replay`, `schema-registry-proxy`, MCP-policy
  CRUD, webhooks, schedule editor). Ship a "Coming soon" stub now.
- **External** — page is an iframe / static content, no `/v1/*` wiring.

Legend for the **Wiring** column: which hooks from §11.2C the page
calls. `SSE` = uses `subscribe()` from `client.ts`.

Route paths are the actual TanStack Router files under
`web-console/src/routes/`. Where a route file does not exist yet, the
"New file" column names the file we add.

#### §1 Foundation (5 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 1.1 | Login / SSO callback | Post-MVP | `auth.callback.tsx` | New | External IdP; then `useSystemVersion()` liveness |
| 1.2 | Tenant switcher (topbar) | **MVP** | component in `__root.tsx` | Edit | `useTenants()` + tenant store |
| 1.3 | Home / dashboard | **MVP** | `index.tsx` | Edit (swap mock) | `useConnectors()`, `useRuns({status:"running"})`, `useAlertsActive()`, `useWaves()`, `useAudit({limit:10})` |
| 1.4 | Global search (Cmd-K) | Post-MVP | `components/command-palette.tsx` | New | `useSearch(q, kind)` |
| 1.5 | Profile & PATs | Post-MVP | `settings.tsx` (tab) | Edit | `usePATs()`, `useCreatePAT()`, `useRevokePAT()` |

#### §2 Connectors (7 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 2.1 | Catalog (browse types) | **MVP** | `connectors.tsx` | Edit (swap mock) | `usePackages()`, `usePackageVersions(name)`, `useTemplates()` |
| 2.2 | Connector type detail | **MVP** | `connectors.$slug.tsx` | Edit (swap mock) | `usePackageVersion(name, version)`, `useLifecyclePackage()` (admin) |
| 2.3 | Create instance wizard | **MVP** | `connections.new.tsx` | Edit (swap mock) | `useSecretRefs()`, `useCreateSecretRef()`, `useCreateConnector()`, `useValidateConnector()`, `useDiscoverConnector()` |
| 2.4 | Instance list | **MVP** | `connections.tsx` | Edit (swap mock) | `useConnectors({status, wave, owner})` |
| 2.5 | Instance detail | Post-MVP | `connections.$id.tsx` | New | `useConnector(id)`, `useConnectorHealth(id)`, `useConnectorCheckpoints(id)`, `useRuns({connector:id})`, `useAudit({resource:...})` |
| 2.6 | Edit / upgrade | Post-MVP | `connections.$id.edit.tsx` | New | `usePatchConnector()`, `useUpgradeConnector()` |
| 2.7 | Teardown | Post-MVP | dialog on 2.5 | Edit | `useTeardownConnector()`, `useDeleteConnector()` |

#### §3 Runs & execution (5 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 3.1 | Runs list | **MVP** | `runs.tsx` | Edit (swap mock) | `useRuns({connector, status, since})` |
| 3.2 | Run detail (SSE) | **MVP** | `runs.$runId.tsx` | Edit (swap mock) | `useRun(id)`, `useRunEvents(id)` **[SSE]**, `useTraces({run_id:id})` |
| 3.3 | Plan preview | Post-MVP | dialog on 2.5 | Edit | `usePlanConnector()` |
| 3.4 | Trigger run | Post-MVP | dialog on 2.5 | Edit | `useExecuteConnector()` |
| 3.5 | Checkpoint browser | Post-MVP | tab on 2.5 | Edit | `useConnectorCheckpoints(id)` |

#### §4 Discovery & schema (3 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 4.1 | Discover output | Post-MVP | drawer on 2.3 / 2.5 | Edit | `useDiscoverConnector()` |
| 4.2 | Dataset lineage | Post-MVP | `lineage.tsx` | New | `useLineage(dataset)`, `useLineageDataset(ns,name)`, `useLineageRun(runId)` |
| 4.3 | Schema registry browser | **Blocked-5.5** | stub `schemas.tsx` | New (stub) | — |

#### §5 Security & access (6 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 5.1 | Secret refs | Post-MVP | `secrets.tsx` | New | `useSecretRefs()`, `useCreateSecretRef()` |
| 5.2 | Rotation status | Post-MVP | drawer on 5.1 | Edit | `useSecretRotation(id)` |
| 5.3 | RBAC roles & bindings | Post-MVP | `rbac.tsx` | New | `useRoles()`, `useBindings()`, `useCreateRole()`, `useCreateBinding()` |
| 5.4 | Approvals inbox | **Blocked-5.5** | `approvals.tsx` | Edit (interim) | `useAudit({action:"approval.requested"})` + `usePolicyDecideApproval()`; **stub UI + banner** noting Phase 5.5 |
| 5.5 | Approvals history | **Blocked-5.5** | tab on 5.4 | Edit | `useAudit({action:"approval.decided"})` (interim) |
| 5.6 | Audit log viewer | Post-MVP | `audit.tsx` | New | `useAudit(filter)` |

#### §6 DLP & residency (4 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 6.1 | DLP policies | Post-MVP | `dlp.policies.tsx` | New | `useDLPPolicies()`, `useCreateDLPPolicy()`, `useUpdateDLPPolicy()`, `useDeleteDLPPolicy()` |
| 6.2 | DLP findings | Post-MVP | `dlp.findings.tsx` | New | `useDLPFindings(filter)` |
| 6.3 | Residency rules | Post-MVP | `residency.tsx` | New | `useResidencyRules()`, `useCreateResidencyRule()`, `useUpdateResidencyRule()`, `useDeleteResidencyRule()` |
| 6.4 | Quarantine browser | Post-MVP | `quarantine.tsx` | New | `useQuarantine(filter)`, `useQuarantineEntry(id)`, `useReleaseQuarantine()`, `usePurgeQuarantine()` |

#### §7 Reliability (6 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 7.1 | DLQ browser | **MVP** (interim) | `dlq.tsx` | Edit (swap mock) | Interim: `useAudit({action:"dlq.parked"})`. Real `useDLQ()` after Phase 5.5. |
| 7.2 | DLQ message detail | **Blocked-5.5** | `dlq.$id.tsx` | New (stub) | Blocked on `/v1/dlq/{id}` |
| 7.3 | Replay job | **Blocked-5.5** | dialog on 7.1 | Edit (stub) | Blocked on `POST /v1/dlq:replay` |
| 7.4 | Health board | Post-MVP | `health.tsx` | New | `useConnectors()` + fan-out `useConnectorHealth(id)` |
| 7.5 | Alerts — active | **MVP** | `alerts.tsx` | New | `useAlertsActive()`, `useAlert(fp)` |
| 7.6 | Alert history | Post-MVP | tab on 7.5 | Edit | `useAlerts({since, until, severity})` |

#### §8 Wave graduation (5 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 8.1 | Waves overview | Post-MVP | `waves.tsx` | New | `useWaves()` |
| 8.2 | Wave detail | Post-MVP | `waves.$id.tsx` | New | `useWave(id)`, `useGraduationLatest(pkg,cap)`, `useGraduationByPackage(pkg)` |
| 8.3a | Propose graduation | Post-MVP | dialog on 8.2 | Edit | `useProposeGraduation()` |
| 8.3b | Apply graduation | Post-MVP | dialog on 8.2 | Edit | `useApplyGraduation()` |
| 8.3c | Reject / rollback | Post-MVP | dialog on 8.2 | Edit | `useRejectGraduation()`, `useRollbackGraduation()` |

#### §9 MCP tool plane (4 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 9.1 | MCP servers | Post-MVP | `mcp-servers.tsx` | Edit (swap mock) | `useMCPServers()`, `useRegisterMCPServer()`, `useDeregisterMCPServer()` |
| 9.2 | Exposed tools | Post-MVP | tab on 9.1 | Edit | `useMCPTools(server?)` |
| 9.3 | Invocation log | Post-MVP | `mcp.invocations.tsx` | New | `useMCPInvocations(filter)` |
| 9.4 | Consent policies | **Blocked-5.5** (mutations) | `mcp.policies.tsx` | New (read-only) | `useMCPPolicies()`; POST/PUT/DELETE stubbed |

#### §10 Observability (4 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 10.1 | Traces list | Post-MVP | `traces.tsx` | New | `useTraces(filter)` |
| 10.2 | Trace detail | Post-MVP | `traces.$id.tsx` | New | `useTrace(id)` |
| 10.3 | Grafana embed | External | `grafana.tsx` | New (iframe) | — |
| 10.4 | Runbook index | External | `runbooks.tsx` | New (static) | — |

#### §11 Admin (7 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 11.1 | Tenants | Post-MVP | `admin.tenants.tsx` | New | `useTenants()`, `useTenant(id)`, `useCreateTenant()` |
| 11.2 | Quotas | Post-MVP | `admin.quotas.tsx` | New | `useSetQuota()`, `useClearQuota()`, `useSetQuotaOverride()`, `useClearQuotaOverride()` |
| 11.3 | System settings | Post-MVP | `admin.settings.tsx` | New | `useSettings()`, `useSetSetting()`, `useDeleteSetting()` |
| 11.4 | Version & doctor | Post-MVP | `admin.system.tsx` | New | `useSystemVersion()`, `useDoctor()` |
| 11.5 | Templates | Post-MVP | tab on 2.1 | Edit | `useTemplates()` |
| 11.6 | Packages registry | Post-MVP | `admin.packages.tsx` | New | `usePackages()`, `usePackageVersions(name)`, `useLifecyclePackage()`, `usePublishPackage()` |
| 11.7 | Policies (OPA) | Post-MVP | `admin.policies.tsx` | New | `usePolicyBundles()`, `usePolicyBundle(name)`, `useEvaluatePolicy()`, `useUpsertPolicyBundle()`, `useDeletePolicyBundle()` |

#### §12 Developer (3 pages)

| # | Page | Status | Route file | New file? | Wiring |
|---|---|---|---|---|---|
| 12.1 | API explorer | Post-MVP | `docs.tsx` | Edit | iframe of `/docs` on the gateway |
| 12.2 | Webhook subscriptions | **Blocked-5.5** | `webhooks.tsx` | New (stub) | Blocked on `/v1/subscriptions` |
| 12.3 | SDK & CLI downloads | External | `downloads.tsx` | New (static) | — |

### 11.4 Page-count reconciliation

- Total distinct **pages** in `docs/web-console/web-console-pages.md`: **48**.
- Total **wiring rows** in the §11.3 tables above: **59**. The delta
  comes from splitting §8.3 into three (propose / apply / reject-or-rollback)
  and giving dialogs / drawers their own row when they call a
  different hook than the parent page (3.3 plan, 3.4 trigger, 4.1
  discover drawer, 2.7 teardown dialog). Each row still maps to one
  and only one page in `web-console-pages.md`, so the two docs agree
  on scope.
- **MVP loop (Option B):** 9 pages — 1.2, 1.3, 2.1, 2.2, 2.3, 2.4, 3.1, 3.2, 5.4 *(interim)* + 7.1 *(interim)* + 7.5. Ten route files; nine user-visible landmarks. Matches the operator loop we agreed to ship first.
- **Blocked-on-Phase-5.5:** 4.3, 5.4/5.5 (approvals as first-class),
  7.1/7.2/7.3 (real DLQ), 9.4 (mutations), 12.2. Ten pages total — all
  ship as "Coming soon" stubs behind the same shell so nav is stable
  and deep links don't 404.
- **External / static:** 10.3, 10.4, 12.3 — three pages, no wiring.
- **Post-MVP (endpoints already shipped, just need UI):** the
  remaining ~22 pages. These can land in any order once the MVP loop
  is green; §11.6 below recommends a sequence.


### 11.5 Layer 3 — quality bar (applies to every wired page)

Every page migrated in L2 must meet the same four-state contract
**before** it is considered "done":

1. **Loading.** Skeleton rows or a `<Spinner/>`; never a bare blank
   screen. TanStack Query's `isPending` is the source of truth.
2. **Error.** Render the `ApiError.title` (bold) + `detail` (muted) in
   an inline `<Alert variant="destructive">`. On `status === 401` /
   `type === "urn:auth:expired"`, kick the login flow. On
   `status === 403`, show "Missing role: X" derived from
   `problem.detail`.
3. **Empty.** A friendly zero-state with a primary action (e.g.
   "Create your first connector") rather than an empty table body.
4. **Data.** The real render. Never call `.length` on a possibly-undefined
   list; the zod schema at the boundary guarantees array-ness.

Additional contract clauses:

- **SSE lifecycle (§3.2 run detail).** Subscribe on mount, unsubscribe
  on unmount **and** on `runId` change. Buffer events into a ref, not
  state, and flush to state at 60 fps so a chatty run doesn't
  thrash React. Reconnect with exponential backoff on `error`.
- **Cursor pagination.** All list pages use the standard
  `{items, next_cursor}` shape. Wire "Load more" as a
  `useInfiniteQuery` with `getNextPageParam: (last) => last.next_cursor`.
- **Idempotency.** Every mutation hook generates a fresh `crypto.randomUUID()`
  as `X-Idempotency-Key` and stores it on the mutation until success —
  a retry after a 500 uses the **same** key.
- **RBAC-driven action hiding.** On sign-in, fetch
  `GET /v1/rbac/bindings` scoped to the current subject and expose the
  role set via `useRoles()` (Zustand). Every action button wraps in
  `<RequireRole role="operator">` which renders `null` for viewers.
  The server is still the authority (defense in depth); the UI just
  avoids showing buttons that will 403.
- **Tenant isolation.** On tenant switch, call
  `queryClient.clear()` before setting the new tenant id — a stale
  cache from tenant A must never render in tenant B.
- **Never log secrets.** `client.ts` scrubs `Authorization` and
  `X-CF-*` headers from the debug-log path. Response bodies flagged
  by the schema as containing secret material (only `PATIssued` today)
  are never persisted to a query cache — they flow straight through
  `useMutation` result and are dropped on the next render.

### 11.6 Recommended commit sequence

Landed as one commit per bullet (matches the "one large commit per
phase" preference for this repo).

1. **L1 plumbing** — 5 new files + `__root.tsx` + `.env.example`. No
   UI change. Green `pnpm typecheck && pnpm build`.
2. **MVP wiring (Option B, 9 pages).** Swap the mock imports in
   `index.tsx`, `connectors.tsx`, `connectors.$slug.tsx`,
   `connections.tsx`, `connections.new.tsx`, `runs.tsx`,
   `runs.$runId.tsx`, `approvals.tsx` *(interim)*, `dlq.tsx`
   *(interim)*, and add `alerts.tsx`. Ship all ten route edits in one
   commit. Manual smoke against a locally-running `control-plane-api`.
3. **Non-MVP shell.** Add "Coming soon" stubs for every Blocked-5.5
   page and every Post-MVP page we haven't built yet, and wire the
   sidebar so every route is reachable. This is what prevents 404s and
   makes the shell feel complete even though only the MVP loop is
   real.
4. **Post-MVP batches** (one commit each, order dictated by user need):
   - Security batch — 5.1, 5.2, 5.3, 5.6 (secrets, rotation, RBAC, audit).
   - Connector detail batch — 2.5, 2.6, 2.7, 3.3, 3.4, 3.5 (full instance CRUD + run controls).
   - Reliability batch — 7.4, 7.6 (health board, alert history).
   - Observability batch — 10.1, 10.2 (traces).
   - Admin batch — 11.1, 11.2, 11.3, 11.4, 11.6, 11.7 (tenants, quotas, settings, doctor, packages, policies).
   - Discovery batch — 4.1, 4.2 (discover output, lineage).
   - DLP & residency batch — 6.1, 6.2, 6.3, 6.4.
   - Waves batch — 8.1, 8.2, 8.3a/b/c.
   - MCP batch — 9.1, 9.2, 9.3 (read-only; 9.4 waits on 5.5).
   - Foundation extras — 1.1 auth callback, 1.4 command palette, 1.5 PATs.
   - External pages — 10.3, 10.4, 12.1, 12.3.
5. **Phase 5.5 unblock commit.** When `approvals`, `dlq-replay`,
   `schema-registry-proxy`, MCP-policy CRUD, `subscriptions`, and the
   schedule editor land, replace the stubs from step 3 with real
   hooks. Ten pages become real in one commit.
6. **L3 cleanup.** Delete `web-console/src/lib/mock-data.ts`; add
   Playwright smoke that boots the SPA against a local
   `control-plane-api`, signs in with a dev bearer, and walks the
   Option B loop. This is the "no mock survives" gate.

### 11.7 Testing strategy

- **Unit (Vitest).** Every zod schema in §11.2B round-trips at least
  one canonical fixture. Every mutation hook asserts its invalidation
  keys. Client error mapping asserts that a
  `application/problem+json` body → `ApiError` with the right fields.
- **Integration (MSW).** Each page has one MSW test that mounts the
  route, asserts the loading state, resolves the mocked response, and
  asserts the data state. Error and empty states each get one test.
  These are cheap and catch the 90 % of regressions that come from
  cache-key or shape drift.
- **E2E (Playwright).** One spec — `mvp-loop.spec.ts` — walks the
  Option B pages against a locally-running `control-plane-api` (docker
  compose recipe checked in). Blocking CI on this is optional; it's
  the "does the console actually work end-to-end" gate.
- **Contract.** Piggyback on the existing
  `test_openapi_schemathesis.py` — it already property-checks the
  gateway. The SPA schemas in §11.2B are **not** derived from the
  OpenAPI JSON (deliberately — we want a human-curated boundary) but a
  small `test_schemas_match_openapi.py` on the SPA side asserts that
  every path the SPA calls has a corresponding operation in
  `/v1/openapi.json`. Prevents "wired to a route that no longer
  exists" bugs.

### 11.8 Rollout recommendation

**Ship L1 today.** It's five files, zero user-visible change, and
unblocks every subsequent slice. Then ship the MVP wiring commit
(step 2 above) — that's the moment the console stops being a
demo and starts being real. Everything else can land at a cadence
that matches user demand; the checklist in §11.3 is designed so any
row can be picked off in isolation without touching another.

The single most important guardrail: **do not delete `mock-data.ts`
until step 6.** Keeping it around while pages migrate makes it
trivial to A/B a page against its old mock render if something looks
off in production, and the L3 cleanup commit is the audit trail that
proves no page still depends on it.

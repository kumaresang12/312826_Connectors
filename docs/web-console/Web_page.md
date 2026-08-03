# Web Console — Page Inventory

This document lists every page needed to build a web console that manages
and operates the connector framework end-to-end. Pages are grouped by
capability and each row maps to the **real** REST endpoints that back it,
so the UI can be implemented against the shipped control plane (Phases
1–15) without inventing endpoints.

> Conventions
>
> - All API paths are tenant-scoped unless noted otherwise.
> - Auth: OIDC bearer token in `Authorization: Bearer <jwt>`; tenant
>   claim drives row-level filtering.
> - RBAC roles referenced below: `viewer`, `operator`, `approver`,
>   `admin`, `security`, `platform`.

---

## 1. Foundation (shell + auth)

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Login / SSO callback | External OIDC IdP | Obtain bearer token; every other page depends on it. |
| Tenant switcher (top bar) | `GET /v1/tenants`, `GET /v1/tenants/{id}` | Scope the whole UI to one tenant. |
| Home / overview dashboard | Aggregates `/v1/connectors`, `/v1/runs?status=running`, `/v1/alerts/active`, `/v1/waves/current` | At-a-glance health across the estate. |
| Global search | `GET /v1/search?q=` (connector, run, dataset, secret ref) | Jump-to-anything command palette. |
| User profile / API tokens | `GET/POST /v1/me/tokens` | Personal PATs for CLI/CI. |

---

## 2. Connector catalog & instances

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Connector catalog (browse) | `GET /v1/connector-types` | Browse available connector types (ServiceNow, Salesforce, Postgres-CDC, …) with capability metadata badges. |
| Connector type detail | `GET /v1/connector-types/{name}` | Show `spec`, supported capabilities, required scopes, sample config. |
| Create connector instance (wizard) | `POST /v1/connectors` + `POST /v1/connectors/{id}:validate` | Guided: pick type → paste config → resolve `SecretRef`s → `validate` → `discover` preview → save. |
| Connector instance list | `GET /v1/connectors?tenant=…` | Table with status, wave, owner, last run. |
| Connector instance detail | `GET /v1/connectors/{id}` | Tabs: Overview / Config / Runs / Health / Checkpoints / Audit. |
| Edit config / upgrade | `PATCH /v1/connectors/{id}`, `POST /v1/connectors/{id}:upgrade` | Version bumps with dry-run diff. |
| Teardown | `POST /v1/connectors/{id}:teardown` | Confirms and drains before delete. |

---

## 3. Runs, plans, and execution

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Runs list | `GET /v1/runs?connector=&status=&since=` | Filterable run history across connectors. |
| Run detail | `GET /v1/runs/{id}`, `GET /v1/runs/{id}/events` | Timeline of `plan → execute → checkpoint`, streamed events, exit code, metrics. |
| Plan preview | `POST /v1/connectors/{id}:plan` | Show planned batches / partitions before execution. |
| Trigger run | `POST /v1/connectors/{id}:execute` | Manual kick-off with param overrides. |
| Checkpoint browser | `GET /v1/connectors/{id}/checkpoints` | Inspect / rewind CDC or paginated offsets. |
| Schedule editor | `GET/PUT /v1/connectors/{id}/schedule` | Cron / interval / event-driven triggers. |

---

## 4. Discovery & schema

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Discover output | `POST /v1/connectors/{id}:discover` | Tree/table of discovered datasets, columns, types. |
| Schema registry browser | `GET /v1/schemas`, `GET /v1/schemas/{subject}/versions` | Subjects, versions, compatibility mode (backed by `schema-registry-proxy`). |
| Schema diff / compatibility | `POST /v1/schemas/{subject}/compatibility` | Preview breaking changes before publish. |
| Dataset lineage | `GET /v1/lineage?dataset=` | Upstream connector → topic → sink map. |

---

## 5. Security, secrets, and access

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Secret references | `GET /v1/secret-refs` | List Vault-backed `SecretRef`s (never the secret value). |
| Rotation status | `GET /v1/secret-refs/{id}/rotation` | Age, next rotation, last verified. |
| RBAC — roles & bindings | `GET/POST /v1/rbac/roles`, `/v1/rbac/bindings` | Assign `viewer`/`operator`/`approver`/`admin`/`security`/`platform`. |
| JIT approval inbox | `GET /v1/approvals?state=pending`, `POST /v1/approvals/{id}:decide` | Approvers grant time-boxed elevated scopes. |
| JIT approval history | `GET /v1/approvals?state=decided` | Audit trail of who approved what, when, for how long. |
| Audit log viewer | `GET /v1/audit?actor=&action=&since=` | Immutable action log with export. |

---

## 6. DLP & residency

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| DLP policies | `GET/POST /v1/dlp/policies` | Define detectors (regex / classifier) and actions (redact/block/quarantine). |
| DLP findings | `GET /v1/dlp/findings?connector=&severity=` | Findings triage queue with drill-down to the offending record hash. |
| Residency rules | `GET/POST /v1/residency/rules` | Region pinning per tenant / dataset. |
| Quarantine bucket browser | `GET /v1/dlp/quarantine` | Inspect / release / purge held records. |

---

## 7. Reliability — DLQ, replay, health

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| DLQ browser | `GET /v1/dlq?connector=&reason=` | Messages parked by `dlq-replay` with error class, first-seen, count. |
| DLQ message detail | `GET /v1/dlq/{id}` | Payload preview, headers, stack, retry history. |
| Replay job | `POST /v1/dlq:replay` (filter or ids) | Kick off bounded replay with rate-limit; shows progress. |
| Health board | `GET /v1/connectors/{id}/health` for each | Green/amber/red per connector plus SLO burn. |
| Alerts (active) | `GET /v1/alerts/active` | Currently firing alerts from `alerting_rules.yml`. |
| Alert history | `GET /v1/alerts?since=` | Post-mortem timeline. |

---

## 8. Wave graduation (rollout control)

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Waves overview | `GET /v1/waves` | Wave 1..N with population, gates, SLO status. |
| Wave detail | `GET /v1/waves/{id}` | Cohort membership, current gate scores, blockers. |
| Graduation approval | `POST /v1/waves/{id}:graduate` | Move cohort forward once gates are green. |
| Rollback | `POST /v1/waves/{id}:rollback` | Revert to previous wave. |

---

## 9. Northbound MCP tool plane

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| MCP servers | `GET /v1/mcp/servers` | Registered `northbound-mcp` instances and their tenants. |
| Exposed tools | `GET /v1/mcp/tools?server=` | Tools published to LLM clients (name, scopes, schema). |
| Tool invocation log | `GET /v1/mcp/invocations?since=` | Who/what called which tool, args (redacted), latency, outcome. |
| Consent & scope policy | `GET/POST /v1/mcp/policies` | Which client identities can call which tools. |

---

## 10. Observability

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Metrics dashboards (embed) | Grafana via SSO iframe | Per-connector throughput, lag, error rate. |
| Traces | `GET /v1/traces?run=` | Distributed trace per run. |
| Runbook index | Static (mkdocs `tools.build_docs.runbook_index`) | Auto-generated links from `docs/runbooks/`. |
| Gameday exercises | Static (`docs/gameday/`) | Per-SLO drills with copy-paste commands. |

---

## 11. Admin / platform

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| Tenants | `GET/POST /v1/tenants` | Create, suspend, quotas. |
| Feature flags | `GET/POST /v1/flags` | Per-tenant rollout toggles. |
| System settings | `GET/PUT /v1/settings` | Global SMTP, OIDC, Vault, NATS endpoints. |
| Version & doctor | `GET /v1/system/version`, `GET /v1/system/doctor` | Backs the `cf doctor` CLI: DoD-clause checks against the live control plane. |
| Templates / cookiecutter registry | `GET /v1/templates` | List starter repos (`connector-rest`, `connector-db-cdc`, `connector-streaming`) with links to scaffolding. |

---

## 12. Developer experience (in-app)

| Page | Backing endpoint(s) | Purpose |
|---|---|---|
| API explorer | OpenAPI spec at `/v1/openapi.json` | Try-it-out console. |
| Webhook / event subscriptions | `GET/POST /v1/subscriptions` | Outbound webhooks for run/DLQ/alert events. |
| SDK & CLI download | Static | `cf` CLI binaries, `cf-sdk` install snippets. |

---

## Minimum viable console (MVP subset)

If you want to ship a first cut, these are the pages that unlock the
daily operator loop:

1. Login + tenant switcher (§1)
2. Connector list + detail + create wizard (§2)
3. Runs list + run detail with live events (§3)
4. DLQ browser + replay (§7)
5. Alerts active + health board (§7)
6. JIT approval inbox (§5)
7. Audit log viewer (§5)

Everything else (schema registry UI, DLP triage, wave graduation, MCP
policy, admin) can land in follow-up increments without blocking
day-one operations.

---

## Endpoint-to-page cross-reference (quick lookup)

| Endpoint prefix | Primary page(s) |
|---|---|
| `/v1/tenants` | §1, §11 |
| `/v1/connector-types` | §2 |
| `/v1/connectors` | §2, §3, §4 |
| `/v1/runs` | §3 |
| `/v1/schemas` | §4 |
| `/v1/secret-refs` | §5 |
| `/v1/rbac`, `/v1/approvals` | §5 |
| `/v1/audit` | §5 |
| `/v1/dlp`, `/v1/residency` | §6 |
| `/v1/dlq`, `/v1/alerts` | §7 |
| `/v1/waves` | §8 |
| `/v1/mcp` | §9 |
| `/v1/traces` | §10 |
| `/v1/flags`, `/v1/settings`, `/v1/system` | §11 |
| `/v1/subscriptions`, `/v1/openapi.json` | §12 |

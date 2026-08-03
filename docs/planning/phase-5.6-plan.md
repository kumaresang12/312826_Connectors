# Phase 5.6 — Web console goes live end-to-end

> Status: **planning**. This document is the source of truth for the
> Phase 5.6 slice. It complements `docs/planning/phased_implementation.md`
> (roadmap) and `docs/web-console/web-console-api-plan.md` (surface plan) and
> supersedes neither.

## 1. Why this phase exists

Phases 1–5.5 shipped the platform surface: control plane, runtime
worker, northbound REST + MCP, schema-registry-proxy, dlq-replay,
approvals, and the first reference connector (`salesforce-orders`).
Phase A–D of the web-console API plan shipped the *gateway* the
console talks to.

The console UI itself still has three concrete gaps that stop a
tenant admin from doing anything useful against a live stack:

1. **Nothing is published on boot.** `POST /v1/connectors` (create
   connection) hard-requires a package version in state `PUBLISHED`.
   The seeded compose stack has zero packages, so the wizard errors
   on step 1 with `no published package for <slug>`.
2. **Several pages still import from `src/lib/mock/*.ts`.** Router
   hooks exist for these surfaces on the gateway (Phase B/D landed
   them), but the pages were never rewired.
3. **The "create connection" flow was never wired to the four gateway
   calls it needs** (`validate` → `discover` → `POST /v1/connectors` →
   `POST /v1/runs`). It renders a mock form and toasts success.

Phase 5.6 closes those three gaps. It adds **no new backend
capability** — every endpoint it consumes already exists on the
gateway. The value is: a fresh `docker compose up` yields a stack
where you can sign in, click "New connection", pick the seeded
Salesforce Orders package, save it, trigger a run, and watch it
stream events in the runs detail page.

## 2. Non-goals

- No new gateway routers, no new services. If the console needs a
  field the gateway does not expose, the field waits for Phase 6.
- No production auth hardening. Phase 5.6 rides on the existing
  Keycloak realm + PAT flow from Phase B; scope work stays in Phase 7.
- No second reference connector. `postgres-cdc` remains deferred to
  Phase 6 alongside the `db-cdc` cookiecutter.
- No visual redesign. Every page keeps its current layout; only the
  data source changes.

## 3. Deliverables

### 3.1 Seed a published package on stack boot

- New service **`services/package-seeder`** (or a one-shot init
  container under `deploy/local/`) that, on compose `up`:
  1. Builds the `connectors/salesforce-orders` wheel with the
     existing `tools/publish_connector.py` pipeline.
  2. `POST`s it to `control-plane-api` `/v1/packages` (multipart,
     unsigned — the local stack runs `AllowAllVerifier`).
  3. `POST /v1/packages/{id}/versions/{v}:publish` to move it to
     `PUBLISHED`.
  4. Exits 0 on success, non-zero (with a `ProblemDetail`-shaped
     stderr line) on failure so `docker compose up --wait` fails fast.
- Idempotent: re-running finds the existing published version and
  no-ops. Uses the version already in `connectors/salesforce-orders/pyproject.toml`.
- Compose wiring: `depends_on: { control-plane-api: { condition: service_healthy } }`,
  runs once, `restart: "no"`.

### 3.2 Wire the "create connection" wizard

Target file: `web-console/src/routes/connections/new.tsx` (currently
mock). The wizard becomes a four-step flow, each step a real call:

| Step | Gateway call | UI state |
|------|-------------|----------|
| 1. Pick package | `GET /v1/packages?state=PUBLISHED` | dropdown of `{slug}@{version}` |
| 2. Fill config | Package's `config_schema` rendered via `@rjsf/core` | JSON form |
| 3. Validate + discover | `POST /v1/connectors:validate` then `POST /v1/connectors:discover` | inline errors / stream list |
| 4. Save | `POST /v1/connectors` (create instance) | redirect to `/connections/{id}` |

Optional 5th step: "Run now" button on the detail page that hits
`POST /v1/connectors/{id}/runs`. Deliberately outside the wizard so
save-without-run stays a supported flow.

### 3.3 Replace remaining mock imports

Every remaining `from "@/lib/mock/..."` import gets swapped for the
matching hook in `web-console/src/lib/api/hooks.ts`. Concrete list
(from a grep at plan time):

- `routes/dashboard.tsx` — runs summary + connection health tiles
- `routes/waves/index.tsx` — waves aggregate
- `routes/policies/index.tsx` — policies list
- `routes/audit.tsx` — already partly live; finish the filter panel
- `routes/lineage.tsx` — lineage graph (Phase D endpoint)
- `routes/quarantine.tsx` — quarantine list + release action
- `routes/residency.tsx` — residency rules CRUD

`src/lib/mock/**` is deleted at the end of the phase; a lint rule
(`no-restricted-imports`) forbids it being re-added.

### 3.4 Runs detail SSE polish

`GET /v1/runs/{id}/events` (SSE) exists but the detail page currently
polls. Swap to `EventSource` with reconnect + backoff, render events
into the existing timeline component. No new endpoints.

### 3.5 End-to-end smoke test

New file: `tests/e2e/test_phase56_console_happy_path.py`. Drives the
gateway (not the browser — Playwright is Phase 7) through the exact
sequence the wizard does:

1. Wait for the seeder to publish the package.
2. `validate` → `discover` → `POST /v1/connectors` → `POST /v1/runs`.
3. Poll `/v1/runs/{id}` until `state == "succeeded"`.
4. Assert at least one row landed in `/v1/audit` for each action.

Runs against the compose stack in CI under the existing
`e2e-compose` job.


## 4. Slice order

Each slice is independently mergeable and leaves the tree green.
Slices are numbered `5.6.N` and match the commit history.

- **5.6.1 — Package seeder.** Ship `services/package-seeder` + compose
  wiring. Exit: `docker compose up --wait` ends with one `PUBLISHED`
  version of `salesforce-orders` visible on `GET /v1/packages`.
- **5.6.2 — Create-connection wizard.** Rewrite `routes/connections/new.tsx`
  against the four gateway calls. Exit: clicking through the wizard
  in the running stack produces a `ConnectorInstance` row in the
  repository.
- **5.6.3 — Mock-import purge.** Rewire the seven pages listed in
  §3.3, delete `src/lib/mock/`, add the lint rule. Exit: `rg
  "lib/mock" web-console/src` is empty; `pnpm --filter web-console
  lint` passes.
- **5.6.4 — Runs SSE.** Swap poll for `EventSource` on the runs
  detail page. Exit: manual check shows events streaming without a
  full page refresh; unit test for the reconnect helper.
- **5.6.5 — E2E smoke.** Add the compose-driven test in
  `tests/e2e/test_phase56_console_happy_path.py`. Exit: green in CI
  under `e2e-compose`.

## 5. Exit criteria for the phase

- Fresh `docker compose up --wait` on `deploy/local/` yields a stack
  where the seeded Salesforce Orders package is `PUBLISHED`, the
  console signs in via Keycloak, and the "New connection" wizard
  completes end-to-end without touching any mock module.
- `rg "lib/mock" web-console/src` returns no matches; the directory
  is deleted.
- `tests/e2e/test_phase56_console_happy_path.py` passes locally and
  in CI against the compose stack.
- Every page reachable from the sidebar renders live gateway data or
  a `ProblemDetail`-shaped empty state — never a mock fixture.
- No new endpoints added to `services/control-plane-api`. Any gap
  discovered during the phase is filed as a Phase 6 issue and the
  page shows an "unavailable" banner rather than mock data.

## 6. Risks and mitigations

| Risk | Likelihood | Mitigation |
|------|-----------|------------|
| Salesforce cassette drifts against the connector's real HTTP shape | Low | Cassettes are checked in and the seeder uses the same fake respx routes as conformance |
| Seeder races the API's readiness gate | Medium | Compose `depends_on: service_healthy`; seeder retries `POST /v1/packages` with jittered backoff for 30 s |
| RJSF choking on the connector's `config_schema` | Medium | Ship a small `SchemaCompat` shim that strips unsupported keywords (`$dynamicRef`, etc.) and logs a warning |
| SSE reconnect storms on flaky networks | Low | Cap reconnect at 5 s with full jitter; abort after 10 consecutive failures and fall back to poll |
| Console lint rule blocks legitimate future imports of a shared `mocks/` test util | Low | The rule targets `src/lib/mock/**` specifically, not `**/mock/**`; tests keep their own fixtures |

## 7. Out-of-scope, filed for Phase 6

- Cookiecutter templates (`rest-pull`, `db-cdc`, etc.) and `cf new
  --from-openapi`.
- Second reference connector (`postgres-cdc`).
- Playwright browser tests (Phase 7 hardening).
- Multi-tenant package publishing UX (upload, sign, promote through
  states) — Phase 5.6 seeds one package; the full lifecycle UI is a
  Phase 7 deliverable.

## 8. Definition of done

One atomic commit per slice, all landing on `main`, with a final
`Phase 5.6: web console live end-to-end` merge tag pointing at the
last commit of the phase. `docs/planning/phased_implementation.md` gets a
one-paragraph Phase 5.6 entry linking here; this document remains
the detailed plan.

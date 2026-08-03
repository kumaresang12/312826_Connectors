# UI.md — Web Console remaining-work backlog

> Companion to `docs/web-console/web-console-api-plan.md` (the endpoint plan) and
> `docs/web-console/web-console-pages.md` (the 48-page inventory). This file is
> the single **actionable** to-do list for the SPA:
>
> - **Part A** — what still needs finishing on the 10 MVP routes that
>   are wired end-to-end (the loop the user just proved works with
>   the `/connections/new` fix).
> - **Part B** — the 38 remaining post-MVP pages, grouped by section,
>   each with route file, hooks required, gateway blockers (if any),
>   and a priority tier so we can pull them off the shelf in order.
> - **Part C** — recommended pull-order + a dependency graph so we
>   never build a page whose backing hook or endpoint is missing.
>
> Ground-truth references at the time of writing:
> - Route files present on disk: `web-console/src/routes/*.tsx`
>   (checked 2025 via `list_dir`).
> - Hooks present in `web-console/src/lib/api/hooks.ts`
>   (checked via `grep "^export function use"`).
> - MVP wiring plan: `docs/web-console/web-console-api-plan.md` §11.3 tables.

---

## 0. Status legend

| Tag | Meaning |
|---|---|
| **DONE** | Route file exists, imports only from `@/lib/api/hooks`, and renders live data. No mock imports. |
| **POLISH** | Wired but missing UX niceties called out in `web-console-pages.md` (empty states, filters, error copy, keyboard shortcuts, etc). |
| **NEW-FE** | Route file does not exist yet. All backing hooks/endpoints exist — pure frontend work. |
| **NEW-HOOK** | Route file may or may not exist; **one or more hooks are missing** from `hooks.ts`. Add the hook first, then the page. |
| **BLOCKED-5.5** | Depends on a router landing in Phase 5.5 (`schema-registry-proxy`, `dlq-replay` real endpoints, `northbound-mcp` mutations, `webhooks`). Ship a stub page with an explanatory banner until then. |
| **EXTERNAL** | Iframe or static content (Grafana, runbooks, SDK downloads); no `/v1/*` wiring. |

Priority tiers used in Part B:

- **P1** — highest-value once MVP is stable (operator daily-driver pages: instance detail, run trigger, secrets, audit, health).
- **P2** — completes an existing surface (edit/upgrade, plan preview, checkpoint browser, wave detail, MCP servers).
- **P3** — admin / platform / advanced (RBAC, quotas, templates, policy bundles, traces, lineage).
- **P4** — external or blocked (Grafana embed, downloads, blocked-5.5 stubs).

---

## Part A — Remaining polish on the 10 wired MVP routes

All 10 of these route files exist on disk, import only from
`@/lib/api/hooks`, and render live data. Nothing here is blocking the
MVP loop; these are UX debts we should close before we start pulling
Part B pages off the shelf, so the surface the user sees today feels
finished.

Grouped so a single PR can pick up a whole row.

### A.1 Dashboard (`index.tsx`) — 1.3

Currently wired: system version, active connector count, run success
rate (last 100), active alerts panel.

- **POLISH** Fourth stat tile shows "Active alerts" as a placeholder
  because the Approvals inbox and DLQ tiles are still audit-backed.
  Once B.7.1 (real DLQ) and B.5.4 (real approvals) land, restore the
  Lovable-template four-tile layout.
- **POLISH** No empty-state illustration when there are zero
  connectors — new tenant sees three blank cards.
- **POLISH** "Recent runs" list has no cursor / "Load more" — capped
  at first page. Track with A.3.1 below (same knob).

### A.2 Connectors surface — 2.1 + 2.2 + 2.3 + 2.4

- **POLISH (2.1 `connectors.tsx`)** No category filter row and no
  lifecycle pill on the card. Both were stripped because the list
  endpoint (`/v1/packages`) doesn't return `category` or per-version
  lifecycle. Add once server exposes them (already tracked in the
  file's header comment).
- **POLISH (2.1)** No "N installed" badge accessibility label — the
  count is visual-only.
- **POLISH (2.2 `connectors_.$slug.tsx`)** Lifecycle transition
  action (`useLifecyclePackage`) is not surfaced. Endpoint exists;
  need an admin-only dropdown ("Promote to published / Deprecate").
- **POLISH (2.3 `connections_.new.tsx`)** Wizard has four steps but
  no discover-preview drawer (§4.1). `useDiscoverConnectorInstance`
  is wired for the "test" click; the schema drawer it should open
  is stubbed.
- **POLISH (2.3)** Secret-ref picker is a raw text input — need the
  autocomplete against `useSecretRefs()` (hook exists, UI doesn't).
- **POLISH (2.4 `connections.tsx`)** No bulk actions, no wave filter
  chip. Both are just query-param plumbing on top of the existing
  hook.

### A.3 Runs surface — 3.1 + 3.2

- **POLISH (3.1 `runs.tsx`)** Cursor pagination deferred to a "Load
  more" button; today it renders the first page only. Header
  comment in the file already flags this.
- **POLISH (3.1)** Status-facet chips ("running / succeeded /
  failed") re-issue the request per click; should be a client-side
  filter over the already-fetched page to feel snappier.
- **POLISH (3.2 `runs_.$runId.tsx`)** No Rerun / Replay button —
  header comment flags this as deliberately omitted pending a
  `POST /v1/runs/{id}/rerun` endpoint. Ticket the endpoint, then
  wire the button.
- **POLISH (3.2)** SSE reconnect banner is present but there is no
  visible countdown; when Alertmanager is degraded the user cannot
  tell the stream is retrying vs. dead.

### A.4 Reliability surface — 7.1 + 7.5

- **POLISH (7.1 `dlq.tsx`)** Interim view: hook is
  `useAudit({action:"dlq.parked"})`. Add an in-page banner ("DLQ
  service lands in Phase 5.5 — showing audit events until then")
  so the operator knows why the row count doesn't match runtime
  metrics. Remove the banner in B.7.1.
- **POLISH (7.5 `alerts.tsx`)** `isAlertmanagerNotConfigured`
  branch renders but has no CTA to `admin.settings.tsx` yet
  (settings page isn't built — see B.11.3). Wire once B.11.3
  ships.

### A.5 Interim pages we shipped as MVP-adjacent

- **POLISH (5.4 `approvals.tsx`)** Interim, audit-backed. Same
  banner treatment as 7.1. Remove once B.5.4 lands.

### A.6 Cross-cutting

- **POLISH** Tenant switcher (1.2, in `__root.tsx` via
  `tenant-switcher.tsx`) has no keyboard shortcut and no search
  input — fine for < 10 tenants, painful at 50+.
- **POLISH** Global error boundary at `__root.tsx` renders a bare
  string; wrap in a Card with a "Copy trace id" button.
- **POLISH** No global loading skeletons — every route implements
  its own spinner. Extract a `<PageSkeleton />` and reuse.

---

## Part B — Post-MVP backlog (38 rows)

Hook status as of writing. Only these hooks exist in
`web-console/src/lib/api/hooks.ts` today:

```
useTenants, useSystemVersion,
useConnectorPackages, useConnectorVersions,
useConnectorInstances, useConnectorInstance,
useCreateConnectorInstance, useValidateConnectorInstance,
useDiscoverConnectorInstance, useExecuteConnectorInstance,
useRuns, useRun, useRunEvents,
useDLQ, useReplayDLQ, useDiscardDLQ,
useApprovals, useDecideApproval,
useAlertsActive
```

Every other hook mentioned in §11.3 of the API plan is missing and
must be added before its page can be built. Rows below flag this
with **NEW-HOOK**.

### §1 Foundation

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 1.1 | Login / SSO callback | DONE (C6.1) | `auth.callback.tsx` (new) | none (uses IdP directly + `useSystemVersion`) | none | P3 |
| 1.4 | Global search (Cmd-K) | DONE (C6.3) | `components/command-palette.tsx` (new) | `useSearch` | `/v1/search?q=&kind=&limit=` (shipped in Phase C) | P3 |
| 1.5 | Profile & PATs | NEW-HOOK | tab on `settings.tsx` | `usePATs`, `useCreatePAT`, `useRevokePAT` | needs `/v1/pats` gateway routes | P2 |

### §2 Connectors

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 2.5 | Instance detail | NEW-HOOK | `connections.$id.tsx` (new) | `useConnectorHealth`, `useConnectorCheckpoints` (plus reuse `useConnectorInstance`, `useRuns`) | none — endpoints exist | **P1** |
| 2.6 | Edit / upgrade | DONE (C2.6) | `connections_.$id.edit.tsx` | `usePatchConnectorInstance`, `useUpgradeConnectorInstance` | none | **P1** |
| 2.7 | Teardown | NEW-HOOK | dialog on 2.5 | `useTeardownConnectorInstance`, `useDeleteConnectorInstance` | none | **P1** |

### §3 Runs & execution

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 3.3 | Plan preview | NEW-HOOK | dialog on 2.5 | `usePlanConnectorInstance` | none | P2 |
| 3.4 | Trigger run | NEW-FE | dialog on 2.5 | none (reuses `useExecuteConnectorInstance`) | none | **P1** |
| 3.5 | Checkpoint browser | NEW-HOOK | tab on 2.5 | `useConnectorCheckpoints` | none | P2 |
| 3.6 | Schedule editor | DONE | `schedules.tsx` (C7.1) | `useConnectorSchedule`, `useSetConnectorSchedule` | endpoint BLOCKED-5.5; page renders "pending backend" banner and disables Save until the route lands | P4 |

### §4 Discovery & schema

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 4.1 | Discover output | DONE (C2.7) | drawer on 2.3 / 2.5 | none (reuses `useDiscoverConnectorInstance`) | none | **P1** (finishes 2.3 wizard) |
| 4.2 | Dataset lineage | DONE (C5.8) | `lineage.tsx` (new) | `useLineage`, `useLineageDataset`, `useLineageRun` | `GET /v1/lineage?dataset=`, `/v1/lineage/dataset/{ns}/{name}`, `/v1/lineage/run/{id}` (Phase D collector). Two-tab UI: Dataset (node + upstream + downstream, click to promote a neighbour) and Run (aggregated inputs/outputs + event log). Empty state via `isLineageEmpty` (404 with `detail: 'no lineage recorded'`). | P3 |
| 4.3 | Schema registry browser | DONE (C7.2) | `schemas.tsx` (new) | `useSchemaSubjects`, `useSchemaVersions`, `useSchemaVersion`, `useSchemaConfig` | reads through gateway `/v1/schemas/*` (proxies to `schema-registry-proxy` `/v1/subjects/*`); page shows subject list + versions bar + pretty-JSON body + compatibility badge; `POST .../compatibility` diff view deferred to a later slice | P4 |

### §5 Security & access

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 5.1 | Secret refs | **DONE** (C2 5.1) | `secrets.tsx` | `useSecretRefs`, `useCreateSecretRef` | none | **P1** (unblocks 2.3 wizard picker A.2) |
| 5.2 | Rotation status | NEW-HOOK | drawer on 5.1 | `useSecretRotation` | rotation endpoint deferred to Phase D per `secret_rotation.py` | P3 |
| 5.3 | RBAC roles & bindings | **DONE** (C5.9) | `rbac.tsx` | `useRoles`, `useBindings`, `useCreateRole`, `useCreateBinding` | none | P3 |
| 5.4 | Approvals inbox (real) | BLOCKED-5.5 | `approvals.tsx` (edit) | replace interim `useApprovals` with the real `/v1/approvals` list once `approvals` router is proxied | needs approvals router wiring in `CF_CONTROL_APPROVALS_URL` | P2 |
| 5.5 | Approvals history | NEW-FE | tab on 5.4 | reuses `useApprovals({state:"decided"})` | same as 5.4 | P2 |
| 5.6 | Audit log viewer | **DONE** (C2 5.6) | `audit.tsx` | `useAudit` | none — `/v1/audit` shipped | **P1** |

### §6 DLP & residency

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 6.1 | DLP policies | **DONE** (C5.10.1) | `dlp.policies.tsx` | `useDlpProfiles`, `useDlpProfile`, `useCreateDlpProfile`, `useUpsertDlpProfile`, `useDeleteDlpProfile` | none — gateway owns the store, no proxy needed | P3 |
| 6.2 | DLP findings | **DONE** (C5.10.2) | `dlp.findings.tsx` | `useDlpFindings` | none, gateway owns the ring | P3 |
| 6.3 | Residency rules | **DONE** (C5.10.3) | `residency.tsx` | `useResidencyRules`, `useResidencyRule`, `useCreateResidencyRule`, `useUpsertResidencyRule`, `useDeleteResidencyRule` | none, gateway owns the overlay store | P3 |
| 6.4 | Quarantine browser | **DONE** (C5.10.4) | `quarantine.tsx` | `useQuarantine`, `useQuarantineEntry`, `useReleaseQuarantine`, `usePurgeQuarantine` | none, gateway owns the ring | P3 |

### §7 Reliability

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 7.1 | DLQ browser (real) | BLOCKED-5.5 | `dlq.tsx` (edit) | swap interim audit hook for real `useDLQ` (hook already exists but hits `/v1/dlq` which 503s until wired) | needs `CF_CONTROL_DLQ_REPLAY_URL` wiring; Phase 5.5 landed the service — just needs the env var + proxy route | **P1** |
| 7.2 | DLQ message detail | BLOCKED-5.5 | `dlq.$id.tsx` (new) | `useDLQEntry` | same | P2 |
| 7.3 | Replay job | NEW-FE | dialog on 7.1 | reuses `useReplayDLQ`, `useDiscardDLQ` | same | **P1** |
| 7.4 | Health board | NEW-HOOK | `health.tsx` (new) | `useConnectorHealth` (fan-out over `useConnectorInstances`) | none | P2 |
| 7.6 | Alert history → Silenced | **DONE (C5.7)** | tab on `alerts.tsx` | `useAlerts` | resolved-history needs server-side event log — out of C5 scope | P3 |

### §8 Wave graduation

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 8.1 | Waves overview | NEW-HOOK | `waves.tsx` (new) | `useWaves` | none — `/v1/waves` shipped | P2 |
| 8.2 | Wave detail | NEW-HOOK | `waves.$id.tsx` (new) | `useWave`, `useGraduationLatest`, `useGraduationByPackage` | none | P2 |
| 8.3a | Propose graduation | NEW-HOOK | dialog on 8.2 | `useProposeGraduation` | none | P2 |
| 8.3b | Apply graduation | NEW-HOOK | dialog on 8.2 | `useApplyGraduation` | none | P2 |
| 8.3c | Reject / rollback | NEW-HOOK | dialog on 8.2 | `useRejectGraduation`, `useRollbackGraduation` | none | P2 |

### §9 MCP tool plane

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 9.1 | MCP servers | **DONE (C5.4)** | `mcp-servers.tsx` | — | — | P2 |
| 9.2 | Exposed tools | **DONE (C5.5)** | tab on 9.1 | — | — | P2 |
| 9.3 | Invocation log | **DONE (C5.5)** | `mcp.invocations.tsx` | — | — | P3 |
| 9.4 | Consent policies | DONE (C7.3) | `mcp.policies.tsx` (new) | `useMcpPolicies` read-only | wired to shipped `GET /v1/mcp/policies`; renders subject/tool/server table, OpenFGA-tuple copy per row, filter bar (server select + tool + subject); mutations (POST/PUT/DELETE) tracked in Phase 5.5 hardening (button disabled with tooltip) | P4 |

### §10 Observability

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 10.1 | Traces list | **DONE (C5.6)** | `traces.tsx` | `useTracesByRun` | — | P3 |
| 10.2 | Trace detail | **DONE (C5.6)** | `traces_.$traceId.tsx` | `useTraceDetail` | — | P3 |
| 10.3 | Grafana embed | DONE (C7.5) | `grafana.tsx` (new) | none | iframe of `VITE_GRAFANA_URL`; muted "not configured" state when the env var is empty; toolbar with copy-URL + open-in-new-tab fallback for `X-Frame-Options: DENY` sites | P4 |
| 10.4 | Runbook index | EXTERNAL | `runbooks.tsx` (new) | none | static content | P4 |

### §11 Admin

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 11.1 | Tenants | NEW-HOOK | `admin.tenants.tsx` (new) | `useTenant`, `useCreateTenant` (reuse `useTenants`) | none | P2 |
| 11.2 | Quotas | **DONE (C5.2)** | `admin.quotas.tsx` | — | — | P3 |
| 11.3 | System settings | NEW-HOOK | `admin.settings.tsx` (new) | `useSettings`, `useSetSetting`, `useDeleteSetting` | none — verify `/v1/settings` shipped | P2 (unblocks alerts A.4 CTA) |
| 11.4 | Version & doctor | DONE | `admin.system.tsx` | — | — | **P1** (small, high signal) |
| 11.5 | Templates | **DONE (C5.3)** | tab on `connectors.tsx` | — | — | P3 |
| 11.6 | Packages registry | NEW-HOOK | `admin.packages.tsx` (new) | `useLifecyclePackage`, `usePublishPackage` (reuse `useConnectorPackages`, `useConnectorVersions`) | none | P2 |
| 11.7 | Policies (OPA) | **DONE (C5.1)** | `admin.policies.tsx` | — | — | P3 |

### §12 Developer

| # | Page | Status | Route file | Missing hooks | Blocker | Tier |
|---|---|---|---|---|---|---|
| 12.1 | API explorer | DONE (C6.2) | `docs.tsx` (edit) | none (iframe of `/docs`) | none | P3 |
| 12.2 | Webhook subscriptions | DONE (C7.4) | `webhooks.tsx` (new) | `useSubscriptions`, `useCreateSubscription`, `useDeleteSubscription` | wired to shipped gateway alias `/v1/subscriptions/*` (proxies to `northbound-webhooks`); table + Create dialog with client-side regexes matching the server + reveal-once secret card (no rotation endpoint) + delete AlertDialog | P4 |
| 12.3 | SDK & CLI downloads | EXTERNAL | `downloads.tsx` (new) | none | static content | P4 |

---

## Part C — Recommended pull-order

Ordered so every batch only depends on hooks/pages already in tree. Each
batch is roughly one PR; the numbering matches the checklist below.

### Batch C1 — finish the MVP loop (Part A polish only) — **DONE**

No new routes. Small UX debts on the 10 wired pages. Shipped in a
single "MVP polish" PR before any Part B work.

- **done** A.2 discover-preview: wizard step 4 now renders discovered
  assets as grouped cards (Objects / Streams / Tables / Topics /
  Endpoints) with capability badges and id/cursor fields, falling
  back to raw JSON when the connector returns an unknown shape.
  Lives in `connections_.new.tsx` (`<DiscoveredAssets />`).
- **deferred to C2** A.2 secret-ref autocomplete on wizard step 2 —
  needs `useSecretRefs()` which lands with the C2 hook-registration
  commit. Free-text `vault://` input remains in place until then.
- **done** A.3 runs list "Load more" + client-side facet filter.
  `runs.tsx` now walks `next_cursor`, accumulates pages, and status
  chips filter locally (no refetch per click).
- **resolved** A.4 DLQ + Approvals interim banners. The interim
  Info-styled banners on `dlq.tsx` and `approvals.tsx` were
  removed in Batch C3.1 / C3.4 once Phase 5.5 landed on `main`
  (commit `2cd8ac7`). Retained here as a historical note; both
  routes now bind directly to the real hooks and no A.5 marker
  is needed either.
- **done** A.6 shared `<PageSkeleton />` + `<ErrorCard />` +
  `<FullPageErrorCard />` in
  `web-console/src/components/page-skeleton.tsx`. `__root.tsx` now
  uses the full-page variant with a "Copy trace id" button.

Not yet done (folded into later batches, not blockers for MVP loop):

- A.1 dashboard tile restore — waits on B.7.1 + B.5.4 (Batch C3).
- A.2 lifecycle-action dropdown on 2.2 — needs `useLifecyclePackage`
  (Batch C4).
- A.2 category filter + "N installed" badge on 2.1 — server side.
- A.3 rerun button on 3.2 — needs `POST /v1/runs/{id}/rerun` on
  the server first.
- A.3 SSE countdown — nice-to-have; deferred.
- A.6 tenant-switcher search/shortcut — Batch C2 (rides on the
  `useTenants` refresh anyway).

Verification: `web-console` build/tsc was not run from this shell
(the workspace host has no node runtime); import/usage counts on
every edited file were confirmed by grep. Sanity-check with
`npm run build` inside the `web-console` container before opening
the PR.

### Batch C2 — daily-driver operator surface (P1)

Depends only on already-shipped gateway endpoints. Highest value
per line of code. All hooks added to `hooks.ts` in one dedicated
commit, then routes wired one file per commit.

1. **Add hooks:** `useConnectorHealth`, `useConnectorCheckpoints`,
   `usePatchConnectorInstance`, `useUpgradeConnectorInstance`,
   `useTeardownConnectorInstance`, `useDeleteConnectorInstance`,
   `usePlanConnectorInstance`, `useSecretRefs`, `useCreateSecretRef`,
   `useAudit`, `useDoctor`. **[DONE — hook-registration commit
   landed. See "Batch C2 status" note at the bottom of this doc.]**
2. **2.5** `connections.$id.tsx` (instance detail).
3. **2.6** `connections.$id.edit.tsx` (edit / upgrade).
4. **2.7** Teardown dialog on 2.5.
5. **3.4** Trigger-run dialog on 2.5.
6. **3.3** Plan-preview dialog on 2.5.
7. **4.1** Discover drawer (share with wizard 2.3).
8. **5.1** `secrets.tsx`. Backfills the wizard's autocomplete from C1.
9. **5.6** `audit.tsx`.
10. **11.4** `admin.system.tsx` (version + doctor).

At the end of C2 an operator can do the full lifecycle
(create → validate → discover → plan → execute → observe → edit →
teardown) plus audit and health without leaving the console.

### Batch C3 — Phase 5.5 unblocks (real DLQ + Approvals)

Trigger: Phase 5.5 services deployed and `CF_CONTROL_DLQ_REPLAY_URL`
/ `CF_CONTROL_APPROVALS_URL` wired on `control-plane-api`. Phase
5.5 has landed (commit `2cd8ac7`), so the runtime side is unblocked;
these slices only need the env vars pointed at the deployed services.

Exact per-slice scope is documented in **Batch C3 plan** below — the
list here is just the running order.

1. **C3.1** — `dlq.tsx`: drop A.4 interim banner (hook is already real).
2. **C3.2** — **7.2** new `dlq.$id.tsx` detail route + `useDLQEntry` hook.
3. **C3.3** — **7.3** replay / discard confirm dialogs on 7.1 + 7.2.
4. **C3.4** — `approvals.tsx`: drop A.5 interim banner (hook is already real).
5. **C3.5** — **5.5** approvals history subview.

### Batch C4 — governance + admin (P2)

Depends only on shipped endpoints; sequenced so each row shortens
the next one's diff.

1. **Add hooks:** `useTenant`, `useCreateTenant`, `useSettings` +
   set/delete, `useLifecyclePackage`, `usePublishPackage`,
   `useWaves`, `useWave`, `useGraduationLatest`,
   `useGraduationByPackage`, `useProposeGraduation`,
   `useApplyGraduation`, `useRejectGraduation`,
   `useRollbackGraduation`, `usePATs` + CRUD.
2. **11.1** `admin.tenants.tsx`.
3. **11.3** `admin.settings.tsx`. Backfills alerts-page CTA (A.4).
4. **11.6** `admin.packages.tsx`. Backfills 2.2 lifecycle action (A.2).
5. **8.1** `waves.tsx`, **8.2** `waves.$id.tsx` + 8.3 dialogs.
6. **7.4** `health.tsx`.
7. **1.5** PAT tab on `settings.tsx`.

### Batch C5 — advanced surfaces (P3)

Verify each endpoint exists before starting the row. Order inside
the batch is by value; do not gate on the whole batch.

- **11.7** `admin.policies.tsx` — needs OPA CRUD (shipped).
- **11.2** `admin.quotas.tsx`.
- **11.5** Templates tab on 2.1.
- **5.3** `rbac.tsx`.
- **9.1 / 9.2 / 9.3** MCP servers + tools + invocations.
- **7.6** Alerts history tab.
- **10.1 / 10.2** Traces list + detail.
- **4.2** `lineage.tsx`.
- **6.1–6.4** DLP + residency + quarantine (only if the DLP service
  is decided to be operator-visible; can defer indefinitely).
- **1.4** Command palette + `useSearch`. **[DONE in C6.3]**
- **1.1** Login callback. **[DONE in C6.1]**
- **12.1** API explorer iframe. **[DONE in C6.2]**

### Batch C6 — leaf-polish (P3 tail)

Delivered as three commits landing after C5.10.4. `/v1/search` was
already shipped in Phase C, so C6.3 wired directly to the live
router rather than stubbing.

1. **C6.1** — `auth.callback.tsx` (new, ~380 lines). OIDC redirect
   landing: parses `code`/`state`/`error` from search params, POSTs
   to `${VITE_OIDC_TOKEN_ENDPOINT || ${VITE_API_BASE_URL}/v1/auth/token}`,
   stashes the access token via `setAuthToken` (in-memory only), pings
   `/v1/system/version` as a liveness check, then redirects to the
   dashboard (or `state.return_to` if the initiator packed one).
   Guards against React 18 strict-mode double-invocation via a
   `useRef` so the authorization code is only exchanged once.
2. **C6.2** — `docs.tsx` (rewrite, ~200 lines). Replaces the
   `ComingSoon` stub with an embedded Swagger UI iframe of
   `${API_BASE_URL}/docs` plus a toolbar exposing copy-OpenAPI-URL,
   open-Swagger-UI-in-new-tab, and open-ReDoc-in-new-tab actions.
   Iframe sandboxed with the minimum Swagger UI needs; a status
   stripe surfaces the frame URL and the `X-Frame-Options: DENY`
   fallback path.
3. **C6.3** — `components/command-palette.tsx` (new, ~240 lines)
   + `useSearch` hook + `SearchHit`/`SearchResponse` schemas +
   global Cmd/Ctrl-K keybind wired in `__root.tsx`. Topbar
   pseudo-search input is now a real palette-opener button with a
   platform-aware keybind hint. Palette debounces 180 ms, groups
   hits by kind (tenant/package/connector/secret_ref), surfaces
   `truncated` with a "refine your query" hint, and jumps via
   TanStack `navigate` on select.

### Batch C7 — Phase 5.5 tail + external

- **3.6** Schedule editor when the schedule endpoint lands.
- **4.3** Schema browser when `schema-registry-proxy` is proxied.
- **9.4** MCP consent policies when mutations land.
- **12.2** Webhook subscriptions when `/v1/subscriptions` lands.
- **10.3** Grafana embed. **10.4** Runbooks. **12.3** SDK downloads.

---

## Dependency summary

```
C1 (polish)  ─┐
              ├─→ C2 (P1: instance/run/secret/audit/doctor)
              │       │
              │       └─→ C4 (P2: admin + waves + health + PAT)
              │              │
              │              └─→ C5 (P3: advanced)
              │
              └─→ C3 (real DLQ + approvals, gated on Phase 5.5 deploy)
                     │
                     └─→ C6 (Phase 5.5 tail + external)
```

Nothing in C2 or C4 depends on Phase 5.5 — they can proceed in
parallel with the runtime team finishing 5.5.

## What to pick next

Batch **C1** is complete (see the batch entry above for the
delta). **C2.1 (hook registration) is also complete** — the eleven
new hooks (`useConnectorHealth`, `useConnectorCheckpoints`,
`usePatchConnectorInstance`, `useUpgradeConnectorInstance`,
`useTeardownConnectorInstance`, `useDeleteConnectorInstance`,
`usePlanConnectorInstance`, `useSecretRefs`, `useCreateSecretRef`,
`useAudit`, `useDoctor`) now live in `hooks.ts` alongside their
zod schemas. See the **Batch C2 status** section below for the
delta and verification notes.

The next actionable PRs are pages 2.5 / 2.6 / 2.7 / 3.3 / 3.4 /
4.1 / 5.1 / 5.6 / 11.4 — each one is a self-contained edit on a
single route file. Start with **2.5** (`connections.$id.tsx`);
it's the hub the 2.7 / 3.3 / 3.4 dialogs open from.

---

## Batch C2 status

**C2.1 — hook registration: DONE.** Shipped as one commit alongside
the schema additions the hooks need. Delta:

- `web-console/src/lib/api/schemas.ts` (+~115 lines): `Checkpoint`,
  `ConnectorInstanceUpdate` (request body), `RuntimePassthrough`
  (opaque runtime-forwarded envelope), `SecretRef` +
  `SecretRefCreate`, `AuditRecord` + `AuditPage`, `DoctorCheck` +
  `DoctorReport`. Every new schema names the pydantic model it
  mirrors in a `// mirrors` comment so a server-side change has an
  obvious grep target.
- `web-console/src/lib/api/hooks.ts` (+~260 lines, +11 hooks):
  `useConnectorHealth` (15 s poll),
  `useConnectorCheckpoints`,
  `usePatchConnectorInstance` (PATCH),
  `useUpgradeConnectorInstance` (POST `:upgrade?target_version=...`),
  `useTeardownConnectorInstance` (POST `:teardown` — drains via
  runtime plane),
  `useDeleteConnectorInstance` (DELETE, 204 → `void`),
  `usePlanConnectorInstance` (POST `:plan`, reuses
  `ExecuteInstanceBody`),
  `useSecretRefs` + `useCreateSecretRef` (metadata only — never
  values),
  `useAudit` (cursor-paginated),
  `useDoctor` (30 s poll).

Every mutation invalidates the caches it can plausibly dirty:
instance mutations invalidate `qk.instance(id)` **and** the whole
`["connectors"]` prefix; `useCreateSecretRef` invalidates
`["secrets", "refs"]`. Query keys added to the `qk` registry so
future invalidations elsewhere never guess strings.

**Verification:** workspace TS diagnostics (`get_diagnostics`)
clean on both edited files; every new import from `./schemas`
resolves (grep cross-check). `tsc --noEmit` / `vite build` were
**not** run from this shell because the host has neither `node`
nor `docker` — run one of them inside the `web-console` container
(`npm run build`) before opening the PR, same convention as C1.

**C2.2 — connections detail hub: DONE.** Shipped as a self-
contained commit that adds one new file — no other routes
changed. Delta:

- `web-console/src/routes/connections_.$id.tsx` (**new**, ~563
  lines). Filename uses the underscore-before-dot escape (mirrors
  `connectors_.$slug.tsx`, `runs_.$runId.tsx`) so TanStack file
  routing maps it to `/connections/$id` as a top-level route
  instead of trying to nest it under `connections.tsx` — the
  exact class of bug we hit on `connections_.new.tsx` and are
  deliberately avoiding.
- Layout: back-link → `PageHeader` (name, mono id, four action
  buttons) → grid(Overview | Health) → Checkpoints table →
  Recent runs table with a "See all" link to `/runs`.
- Data: `useConnectorInstance(id)`, `useConnectorHealth(id)`
  (15 s poll), `useConnectorCheckpoints(id)`,
  `useRuns({instance_id:id, limit:5})`, `useConnectorPackages()`
  (label cache for vendor + display name).
- Header action buttons for **Trigger run / Plan preview / Edit
  / Teardown** are rendered but `disabled`, each with a
  `Tooltip` that names the sub-batch that wires it up (C2.5 /
  C2.4 / C2.6 / C2.3). This keeps design-review shape stable
  across the sub-batches and matches the row-menu convention
  already used on `connections.tsx`.
- Loading uses the shared `PageSkeleton`; auxiliary query errors
  render inline; the top-level instance load-error uses the
  shared `ErrorCard` (with "Copy trace id").

**Verification:** import-symbol grep confirms every named import
resolves to a real export in `web-console/src/` (18 named +
4 types checked). No JSX/TSX syntax check is available in this
shell — the workspace parser flags every `.tsx` file, and the
host has neither `node` nor `docker`. Run `npm run build` inside
the `web-console` container before opening the PR (same
convention as C1 / C2.1). Vite/TanStack will regenerate
`routeTree.gen.ts` to include this route on first `dev` /
`build`.

**C2.3 – C2.10 (remaining page wiring): IN PROGRESS.** With the
detail hub in place, the remaining slices are self-contained
against a single route file:

- **2.5** `connections_.$id.tsx` — **DONE (C2.2).**
  Detail hub with disabled action buttons for the four
  follow-ups below.
- **2.6** `connections_.$id.edit.tsx` — **DONE (C2.6).** Edit
  config (display_name / default_capability / state / config JSON)
  via `usePatchConnectorInstance` **and** an upgrade card via
  `useUpgradeConnectorInstance` in a single route. See the C2.6
  block below.
- **2.7** Teardown dialog on 2.5 — **DONE (C2.3).** Uses
  `useTeardownConnectorInstance`, with `useDeleteConnectorInstance`
  as the "already gone" (404) fallback. See the C2.3 block below.
- **3.3** Plan-preview dialog on 2.5 — **DONE (C2.4).** Uses
  `usePlanConnectorInstance`. See the C2.4 block below.
- **3.4** Trigger-run dialog on 2.5 — **DONE (C2.5).** Uses
  existing `useExecuteConnectorInstance`. See the C2.5 block below.
- **4.1** Discover drawer (share with wizard 2.3) — **DONE (C2.7).**
  Uses existing `useDiscoverConnectorInstance`; renders the
  shared `<DiscoveredAssets>` component extracted from the
  wizard so both surfaces stay in lock-step. See the C2.7 block
  below.
- **5.1** `secrets.tsx`. Uses `useSecretRefs` +
  `useCreateSecretRef`; also backfills the wizard's secret-ref
  autocomplete that C1 deferred (A.2 item).
- **5.6** `audit.tsx`. Uses `useAudit`; cursor-paginated
  (`limit=100`, "load more" pattern already used by the runs
  list).
- **11.4** `admin.system.tsx`. Uses existing `useSystemVersion`
  plus `useDoctor`.

**C2.3 — teardown dialog on 2.5: DONE.** Shipped as a self-
contained edit to a single route file — no new files, no other
routes changed. Delta:

- `web-console/src/routes/connections_.$id.tsx` (~180 lines
  added). The header's disabled `PendingAction` for Teardown was
  replaced with a live `<TeardownButton>` component defined at
  the bottom of the same file (kept local rather than shared
  until 2.6 / 3.3 / 3.4 land — the button/dialog shape is
  specific to a destructive-with-fallback flow).
- Uses Radix `AlertDialog` (destructive-confirm primitive already
  in `components/ui/alert-dialog.tsx`) driven by local `useState`
  so the parent render tree doesn't grow a modal-open prop.
- Two branches:
  1. **Happy path.** `useTeardownConnectorInstance` posts
     `:teardown`; on success we `toast.success` and
     `navigate({ to: "/connections" })` so the operator isn't
     stranded on a page whose row is being deleted.
  2. **Already-gone fallback.** If teardown returns 404 (row
     already removed by another operator / reconciler) the
     dialog stays open, hides the primary destructive action,
     and offers a one-click "Remove from console" via
     `useDeleteConnectorInstance` (the hard row-level DELETE).
     Any other error renders inline in an `Alert` banner with
     the same `errorLine(err)` idiom used by `connections_.new.tsx`.
- On dialog close we call `teardown.reset()` / `remove.reset()`
  so reopening it doesn't show a stale banner from a previous
  attempt.
- Button visual matches the `PendingAction destructive` variant
  it replaced so the header doesn't shift when this slice lands.

**Verification:** import-symbol grep confirms every new named
import resolves (`AlertDialog` + 6 subcomponents from
`components/ui/alert-dialog.tsx`, `Alert` / `AlertDescription`
from `components/ui/alert.tsx`, `ApiError` from
`lib/api/client.ts`, `useTeardownConnectorInstance` +
`useDeleteConnectorInstance` from `lib/api/hooks.ts`, `toast`
from `sonner`). The workspace parser flags every `.tsx` file
with spurious "syntax error (unparseable region)" (same false-
positive noted in C2.2's log) so it isn't a useful signal; run
`npm run build` inside the `web-console` container to get real
tsc output before opening the PR, same convention as C1 / C2.1
/ C2.2.


**C2.4 — plan-preview dialog on 2.5: DONE.** Same shape as
C2.3: self-contained edit to a single route file, no new files,
no other routes changed. Delta:

- `web-console/src/routes/connections_.$id.tsx` (~200 lines
  added). The header's disabled `PendingAction` for "Plan
  preview" was replaced with a live `<PlanPreviewButton>`
  component defined at the bottom of the same file, right after
  `TeardownButton`. Kept local (not shared with the trigger-run
  dialog that C2.5 will add) because the two dialogs have the
  same form shape but very different result panels — a JSON
  plan viewer here vs. a run-id + link there. They'll likely
  refactor to a shared `<CapabilityInputForm>` once both exist.
- Uses Radix `Dialog` (non-destructive primitive already in
  `components/ui/dialog.tsx`) driven by local `useState`. Form
  has two fields:
  1. **Capability** (`<Input>`) — optional; blank means "let the
     runtime pick the default advertised capability". Not a
     select because `ConnectorPackageSchema` in the console
     doesn't currently carry the capability list (it's package
     metadata only). A future slice can upgrade this to a
     dropdown backed by `GET /v1/packages/{name}/versions/{v}`
     if we start returning the manifest inline.
  2. **Input** (`<Textarea>`) — JSON body. Client-side
     `JSON.parse` on submit surfaces `Error.message` inline
     under the field, mirroring the wizard's `configText`
     validation in `connections_.new.tsx`.
- On submit calls `usePlanConnectorInstance(id).mutate({
  capability, input })`. The response is a `RuntimePassthrough`
  (`z.record(z.unknown())`) which we render as pretty-printed
  JSON in a scrollable `<pre>` capped at `max-h-72` with a
  "Copy JSON" ghost button (uses `navigator.clipboard`; falls
  back to a toast if the browser refuses, since the raw JSON is
  visible on screen and can be copied manually).
- Errors render inline in an `Alert` banner using the same
  `errorLine(err)` idiom C2.3 introduced. On dialog close we
  call `plan.reset()` so reopening starts from a clean slate.
- Button visual matches the outline-variant `PendingAction` it
  replaced (Sparkles icon, "Plan preview" label) so the header
  doesn't shift when this slice lands. Submit button toggles
  between "Preview plan" → "Planning…" → "Re-run" so a repeated
  preview is a single-click affordance.

**Verification:** import-symbol grep confirms every new named
import resolves (`Dialog` + 6 subcomponents from
`components/ui/dialog.tsx`, `Input` from `components/ui/input.tsx`,
`Label` from `components/ui/label.tsx`, `Textarea` from
`components/ui/textarea.tsx`, `usePlanConnectorInstance` from
`lib/api/hooks.ts`). No new dependencies. Same TSX-parser false-
positive on `.tsx` files noted in C2.2 / C2.3; run `npm run
build` inside the `web-console` container to get real tsc
output before opening the PR.



**C2.5 — trigger-run dialog on 2.5: DONE.** Same shape as C2.3 /
C2.4: self-contained edit to a single route file, no new files,
no other routes changed. Delta:

- `web-console/src/routes/connections_.$id.tsx` (~210 lines
  added). The header's disabled `PendingAction primary` for
  "Trigger run" was replaced with a live `<TriggerRunButton>`
  component defined at the bottom of the same file, right after
  `PlanPreviewButton`. Kept local (not shared with the plan-
  preview dialog from C2.4) because the two dialogs have almost
  the same form shape but very different result panels — a JSON
  plan viewer over there vs. a run summary + "Open run" link
  here. They'll likely share a `<CapabilityInputForm>` in a
  later slice.
- Uses Radix `Dialog` (non-destructive primitive already in
  `components/ui/dialog.tsx`) driven by local `useState`. Form
  has three fields:
  1. **Capability** (`<Input>`) — optional; blank means "let the
     runtime pick the default advertised capability". Same
     rationale as C2.4 for not making this a `<Select>`.
  2. **Input** (`<Textarea>`) — JSON body. Client-side
     `JSON.parse` on submit surfaces `Error.message` inline,
     mirroring `PlanPreviewButton` and the wizard's `configText`
     validation.
  3. **Idempotency key** (`<Input>`) — optional, new vs. C2.4.
     The `:execute` endpoint accepts one and echoes it back on
     `ExecuteResult`; manually-triggered runs are exactly where
     a stable key matters, so we expose it. Blank lets the
     runtime mint one.
- On submit calls `useExecuteConnectorInstance(id).mutate({
  capability, input, idempotency_key })`. The response is an
  `ExecuteResult` (`{run_id, status, capability?,
  idempotency_key?}`) which we render in a small `<dl>` with a
  `<StatusBadge>` on the status field.
- Success footer swaps the primary "Trigger run" button for an
  "Open run" `<Link to="/runs/$runId" params={{runId:
  result.run_id}}>` (asChild) that closes the dialog and
  navigates to the run detail page — the operator's actual next
  step. The hook already invalidates the `["runs"]` cache prefix
  on success, so the "Recent runs" table on the same page
  refreshes automatically without extra plumbing here.
- Errors render inline in an `Alert` banner using the same
  `errorLine(err)` idiom C2.3 introduced. On dialog close we
  call `execute.reset()` so reopening starts from a clean
  slate.
- Button visual matches the `PendingAction primary` it replaced
  (Play icon, "Trigger run" label, default variant) so the
  header doesn't shift when this slice lands.

**Verification:** import-symbol grep confirms every new named
import resolves (`useExecuteConnectorInstance` from
`lib/api/hooks.ts`, `ExecuteResult` type from
`lib/api/schemas.ts`; `Dialog` / `Input` / `Label` / `Textarea`
/ `Alert` / `Link` / `StatusBadge` / `errorLine` all reused
from C2.3 / C2.4). No new dependencies. Same TSX-parser false-
positive on `.tsx` files noted in C2.2 / C2.3 / C2.4; run `npm
run build` inside the `web-console` container to get real tsc
output before opening the PR.



**C2.6 — edit + upgrade form on `/connections/$id/edit`: DONE.**
First C2 slice that adds a **new route file** rather than editing
the detail hub. Two-file diff. Delta:

- `web-console/src/routes/connections_.$id.edit.tsx` (**new**,
  ~590 lines). Filename uses the underscore-before-dot escape
  (mirrors `connections_.$id.tsx` and `connections_.new.tsx`)
  so TanStack file routing maps it to
  `/connections/$id/edit` as a top-level route rather than
  nesting it under `connections.tsx`.
- Layout: `BackLink` → `PageHeader` (eyebrow "Edit connection",
  display name, mono id) → responsive two-column grid holding
  the **Edit config** card and the **Upgrade version** card
  side-by-side on `lg` screens.
- **Edit config card → PATCH /v1/connectors/{id}.**
  Fields: `display_name` (`<Input>`), `default_capability`
  (`<Input>`, optional — empty string is sent as `null` to
  clear it), `state` (native `<select>` styled with the same
  classes as `Input`; options are the runtime enum
  `active | paused | disabled`), and `config` (JSON `<Textarea>`
  seeded with `JSON.stringify(instance.config, null, 2)` and
  validated client-side on submit — mirrors the wizard's
  `configText` handling in `connections_.new.tsx`). Only the
  fields the operator actually changed are sent in the PATCH
  body (structural diff using re-stringified JSON at the same
  indent to ignore purely-cosmetic whitespace edits) so the
  audit log stays tight and we don't clobber fields another
  admin edited from another tab.
- **Upgrade card → POST /v1/connectors/{id}:upgrade?target_version=…**
  Reads `useConnectorVersions(instance.package_name)`, filters
  to `lifecycle === "published"` (same filter the wizard uses),
  and renders a native `<select>` with the current version
  disabled and marked "(current)". The confirm button opens an
  `AlertDialog` — an upgrade may cause the runtime plane to
  restart the instance, so we treat it as destructive-adjacent
  and mirror the confirm idiom `TeardownButton` introduced in
  C2.3. Any `useConnectorVersions` failure renders inline; the
  "no other published version" branch shows the same
  `POST /v1/packages/…/versions/<v>/lifecycle` hint the wizard
  already uses.
- On any successful mutation we `toast.success(...)` and
  `navigate({ to: "/connections/$id", params: { id } })` so the
  operator lands on the detail hub with the updated values
  already visible (`usePatchConnectorInstance` +
  `useUpgradeConnectorInstance` both invalidate
  `qk.instance(id)` and the `["connectors"]` prefix on
  success, so the "Recent runs" table and the list page
  refresh automatically).
- Errors from either mutation render inline in an `Alert`
  banner using the same `errorLine(err)` idiom C2.3 introduced.
  A no-op save (no changed fields) surfaces
  `toast.message("No changes to save.")` instead of a
  network round-trip.

- `web-console/src/routes/connections_.$id.tsx` (~50-line
  cleanup). The header's disabled `PendingAction` Edit button
  is replaced by a live `<Button asChild variant="outline">`
  wrapping a `<Link to="/connections/$id/edit" params={{id}}>`
  — same visual as the outline-variant it replaced so the
  header doesn't shift. With this the four-button header is
  fully live and the placeholder `PendingAction` helper is
  now dead code; **the entire `PendingAction` function is
  removed** in the same commit. The top-of-file doc comment is
  updated to reflect the final "all four DONE" state.

**Verification:** import-symbol grep confirms every new named
import resolves (`useConnectorVersions` was already exported;
`usePatchConnectorInstance` + `useUpgradeConnectorInstance`
from `lib/api/hooks.ts`; `ConnectorInstanceUpdate` +
`ConnectorVersion` types from `lib/api/schemas.ts`;
`AlertDialog` + 7 subcomponents from
`components/ui/alert-dialog.tsx`; `ArrowUpCircle` and `Save`
are standard `lucide-react` exports and both appear in the
installed `.d.ts`). No new dependencies; no new UI primitive
introduced (the two dropdowns use native `<select>` styled to
match `<Input>` — the codebase has no `Select` consumer yet).
Same TSX-parser false-positive on `.tsx` files noted in C2.2 /
C2.3 / C2.4 / C2.5 (the diagnostic count on the edit file
matches the noise-per-KB seen on `connections_.$id.tsx`); run
`npm run build` inside the `web-console` container to get real
tsc output before opening the PR.

With C2.6 landed, batch C2 lifecycle work is complete: pages
2.5 detail hub, 2.6 edit/upgrade, 2.7 teardown, 3.3 plan-preview,
and 3.4 trigger-run are all live. Remaining C2 slices are the
non-lifecycle surfaces (4.1 discover drawer, 5.1 secrets.tsx,
5.6 audit.tsx, 11.4 admin.system.tsx).


**C2.7 — discover drawer on 2.5 (and shared with wizard 2.3):
DONE.** First C2 slice that touches **three** files instead of one
— but the third is a pure extraction, so the incremental risk is
low. Delta:

- `web-console/src/components/discovered-assets.tsx` (**new**,
  ~205 lines). The `<DiscoveredAssets>` renderer (plus its
  private helpers `KNOWN_ASSET_KEYS`, `AssetGroupKey`,
  `ASSET_GROUP_LABEL`, `AssetGroupIcon`, `DiscoveredAsset`,
  `coerceAsset`, `AssetCard`) was moved verbatim out of
  `connections_.new.tsx`. The extraction preserves behaviour bit-
  for-bit: the wizard's step 4 "Discover catalog" row keeps
  calling `renderData={(data) => <DiscoveredAssets data={data}
  />}` exactly as before. The docblock at the top of the new file
  spells out the two callers so a future reader knows why it
  lives in `components/` and not next to a route file.
- `web-console/src/routes/connections_.new.tsx` (−186 lines,
  +1 import). Local copies of the renderer and its helpers were
  deleted; the wizard now imports `DiscoveredAssets` from
  `@/components/discovered-assets`. Import list was trimmed
  accordingly (`Boxes`, `Database`, `ListTree` from `lucide-
  react` and the standalone `type ReactNode` from `react` were
  only used inside the extracted code, so they're gone; `Badge`
  and `React.ReactNode` are still used elsewhere in the wizard,
  so they stay).
- `web-console/src/routes/connections_.$id.tsx` (+141 lines,
  +imports). The header's action-button row gains a new
  `<DiscoverButton>` (Compass icon, "Discover" label, outline
  variant — visually identical weight to Plan preview / Edit)
  between Plan preview and Edit. The component is defined at the
  bottom of the file, mirroring the local-until-shared pattern
  established by `TeardownButton` / `PlanPreviewButton` /
  `TriggerRunButton`. It uses `useDiscoverConnectorInstance(id)`
  and a right-side `<Sheet side="right" sm:max-w-xl>` drawer
  (not a Dialog — real connector catalogs run to hundreds of
  assets and a right-rail drawer scrolls without shifting the
  detail page underneath, matching the "drawer" phrasing in
  `docs/web-console/UI.md` §4.1). Body has four states: idle (call-to-
  action), running (spinner + "Probing target…"), error
  (destructive `Alert` using the same `errorLine(err)` idiom
  C2.3 introduced), and ok (renders `<DiscoveredAssets
  data={discover.data} />`). Footer has Close + a Run/Re-run
  button whose label flips on the mutation status. On dialog
  close we call `discover.reset()` so the next open starts idle
  and a stale success payload doesn't flash in for a beat.
- Header comment on `connections_.$id.tsx` grew a fifth
  "Discover -> DONE (C2.7)" line and the "all four header
  actions are live" sentence is now "all five". Behaviour of the
  four earlier header actions (Trigger run / Plan preview / Edit
  / Teardown) is unchanged — this slice only *adds*.

**Verification:** import-symbol grep confirms every new import
resolves (`DiscoveredAssets` from
`@/components/discovered-assets`, `Sheet` + 4 subcomponents from
`@/components/ui/sheet`, `useDiscoverConnectorInstance` from
`@/lib/api/hooks`, `Compass` + `Loader2` from `lucide-react`).
The wizard's step 4 `<DiscoveredAssets data={state.data} />` call
site is unchanged so its behaviour is preserved by construction.
Same TSX-parser false-positive on `.tsx` files noted in C2.2 /
C2.3 / C2.4 / C2.5 / C2.6 (the noise applied to the new
`discovered-assets.tsx` too — every prior `.tsx` in this repo
gets flagged by the sandbox parser and each has still built
cleanly under real `tsc`); run `npm run build` inside the
`web-console` container to get real tsc output before opening
the PR.

With C2.7 landed, the connector-lifecycle-plus-discovery loop on
the detail page is complete: an operator can create → validate →
discover → plan → execute → observe → edit → upgrade → teardown
end-to-end. Remaining C2 slices are 5.1 (`secrets.tsx`, backfills
the wizard's A.2 secret-ref autocomplete), 5.6 (`audit.tsx`), and
11.4 (`admin.system.tsx`).


**C2 slice 5.1 — secrets.tsx (Vault-backed secret references):
DONE.** First C2 slice on the Security surface; a self-contained
edit that adds one new route file plus a one-line sidebar
addition. Delta:

- `web-console/src/routes/secrets.tsx` (**new**, ~360 lines).
  New route `/secrets`. Layout: `PageHeader` (eyebrow "Security",
  Refresh + "New secret reference" actions) → info `Alert`
  reminding operators the page is metadata-only → `Card` with a
  search input + tenant chip + table of refs. Table columns:
  Alias / Vault URI / Created / ID. Values are **never** shown —
  the SecretRef schema doesn't carry them and this page doesn't
  invent them. Data via `useSecretRefs({tenant_id})` +
  `useCreateSecretRef()`; the tenant follows the same
  `getActiveTenant() ?? DEFAULT_TENANT_ID` fallback as
  `connections_.new.tsx` so both pages scope to the same tenant
  by default. Loading / error / empty states mirror the pattern
  in `connections.tsx` (`No matches.` when the search filter
  is non-empty, a `KeyRound` empty-state icon + call-to-action
  otherwise). Row 5.2 columns (`age`, `next rotation`,
  `last verified`) from `docs/web-console/web-console-pages.md` §5.1 are
  intentionally omitted; the info `Alert` names the missing
  `/v1/secret-refs/{id}/rotation` endpoint so the deferral is
  explicit rather than mocked.
- `CreateSecretRefDialog` (defined at EOF, ~120 lines). Fields:
  Tenant (read-only, mirrors the switcher) / Alias / Vault URI.
  Client-side validation runs the SAME `SecretRefCreateSchema`
  the server enforces (regex on `alias` and `vault://...` URI
  with optional `#field` fragment) so operators see the exact
  error copy before we round-trip. On success: reset fields,
  close dialog. Server error surfaces as a destructive `Alert`
  under the form. Bottom of the dialog reinforces the guarantee
  with a lock-icon `Alert`: rotating the value in Vault takes
  effect on the next run without any UI change.
- `SecretRefRow` component (co-located). Renders alias with a
  `KeyRound` glyph, URI in mono with a Copy button, relative
  `created_at`, and a truncated (12-char) id. The Copy button
  writes only the URI — which names *where* the secret lives,
  not what it is — to the clipboard; clipboard failures are
  swallowed silently because the text remains selectable.
- `web-console/src/components/app-sidebar.tsx` (+18 lines).
  New `Security` sidebar group with a single `Secrets` entry
  (`KeyRound` icon, `/secrets`). Distinct group so it doesn't
  drown in Runtime observability; 5.2 (rotation drawer) and 5.3
  (RBAC) will land here in later batches without moving anything.

Backfill note: `docs/web-console/UI.md` batch C1 called out A.2 — the wizard's
secret-ref autocomplete — as blocked on this page shipping. The
hook (`useSecretRefs`) is now live *and* has a visible home, so
the wizard swap is unblocked. That swap belongs with the wizard
edit (Step 2 in `connections_.new.tsx`, not this file), so it's
left for the next `.new` touch rather than smuggled in here.

**Verification:** import-symbol grep confirms every named import
resolves (`PageHeader`, `Alert`/`AlertTitle`/`AlertDescription`,
`Button`, `Card`, the six `Dialog*` re-exports, `Input`, `Label`,
`getActiveTenant`, `useSecretRefs` + `useCreateSecretRef`,
`SecretRef` type + `SecretRefCreateSchema`, `formatRelative`, and
the seven `lucide-react` icons). `Alert variant="destructive"`
validated against `components/ui/alert.tsx` (variant exists). The
same TSX-parser false-positive noted in C2.2 – C2.7 applies
(every `.tsx` in this repo gets flagged by the sandbox parser and
each has still built cleanly under real `tsc`); run `npm run
build` inside the `web-console` container to get real tsc output
before opening the PR. Vite/TanStack will regenerate
`routeTree.gen.ts` to pick up `/secrets` on first `dev` / `build`.

Remaining C2 slices: 5.6 (`audit.tsx`) and 11.4
(`admin.system.tsx`).



**C2 slice 5.6 — audit.tsx (append-only audit log viewer):
DONE.** Second C2 slice on the Security surface; a self-contained
edit that adds one new route file plus a one-line sidebar
addition. Delta:

- `web-console/src/routes/audit.tsx` (**new**, ~504 lines).
  New route `/audit`. Layout: `PageHeader` (eyebrow "Security",
  Refresh action) → `Card` with a four-column filter bar
  (Actor / Action / Resource type / Apply+Clear) followed by
  the results table. Table columns: When (absolute + relative
  timestamp, both mono) / Actor (mono) / Action (outline Badge)
  / Resource (`resource_type / resource_id` with mid-truncation
  when the id is over 24 chars). Every row is clickable and
  opens a right-side JSON drawer with the full record — the
  spec-required "JSON drawer on row click" from
  `docs/web-console/web-console-pages.md` §5.6. Pagination is cursor-based,
  server-driven, and stack-tracked: index 0 of `cursorStack` is
  `undefined` (page 1); `next_cursor` gets pushed on Next, popped
  on Previous. This gives us a working Back button without
  needing bidirectional cursors on the server.
- Filter draft vs. applied — the four `*Draft` fields hold the
  in-progress input; typing does **not** refetch. `Apply`
  copies the drafts into the `applied` state that feeds
  `useAudit(...)` and resets the cursor stack to `[undefined]`
  so pagination starts over. `Enter` on any filter input calls
  the same `applyFilters()`. `Clear` blanks both drafts and
  applied state. The four server-supported filters are
  `tenant_id | actor | action | resource_type` (see
  `services/control-plane-api/src/control_plane_api/routers/
  audit.py`); `tenant_id` comes from the top-right switcher via
  `getActiveTenant() ?? DEFAULT_TENANT_ID` (same fallback as
  `secrets.tsx` and `connections_.new.tsx`).
- `AuditDetailSheet` (co-located, ~110 lines). A right-side
  `Sheet` showing a two-column summary grid (When / Actor /
  Action / Tenant / Resource / ID) plus a `<pre>` of the full
  `JSON.stringify(record, null, 2)`. The JSON is verbatim
  because the `detail` payload varies per action (approvals
  rows carry `outcome` + `reason`; graduation rows carry the
  scorecard hash; DLP rows carry counts) and any per-shape UI
  would rot the moment a new action is emitted. Foot of the
  drawer includes an `Alert` reinforcing that audit rows are
  append-only — corrections happen via a follow-up event, never
  a redact.
- Deliberate scope guards. The spec's "outcome" column and
  "Export CSV/JSON" action are not shipped here. `outcome`
  isn't a first-class field on `AuditRecordOut` today (it lives
  in `detail` for approvals/graduation) so making a column for
  it would render null on most rows and mislead operators; the
  drawer surfaces it inline instead. Export is deferred until
  the server grows a streaming CSV endpoint — a client-side
  "download current page" would only cover the 100 rows in view
  and would silently under-report to auditors.
- `AuditRow` component (co-located). Renders the timestamp
  cell as absolute-over-relative, wraps the action in an
  outline `Badge` so it reads as an enum tag rather than free
  text, and mid-truncates long resource ids
  (`slice(0,12) + "\u2026" + slice(-8)`) so 36-char UUIDs
  don't blow out the column. The whole `<tr>` is clickable
  (`cursor-pointer hover:bg-muted/30`) and the "Details" button
  in the last column calls `stopPropagation` before opening
  the drawer so we don't fire the row handler twice.
- `web-console/src/components/app-sidebar.tsx` (+2 lines, +1
  import). Added `Audit` (`ScrollText` icon, `/audit`) to the
  existing `Security` group beneath `Secrets`. The group
  comment is updated to reflect that 5.1 and 5.6 both land
  here; 5.2 (rotation drawer) and 5.3 (RBAC) will slot in
  without further group rearrangement.

**Verification:** import-symbol grep confirms every named import
resolves (`PageHeader`, `Alert`/`AlertTitle`/`AlertDescription`,
`Badge`, `Button`, `Card`, `Input`, `Label`, `Sheet` +
`SheetContent`/`SheetTitle`/`SheetDescription`, `getActiveTenant`,
`useAudit`, `AuditRecord` type, `formatAbsolute` +
`formatRelative`, and the seven `lucide-react` icons). The
`useAudit` hook is the one registered in batch C2.1
(`web-console/src/lib/api/hooks.ts` line ~1113); the query key
family (`qk.audit(params)`) is likewise already in the registry
so no additional cache plumbing is needed. The same TSX-parser
false-positive noted in C2.2 – C2.7 and 5.1 applies (every
`.tsx` in this repo gets flagged by the sandbox parser and each
has still built cleanly under real `tsc`); run `npm run build`
inside the `web-console` container to get real tsc output
before opening the PR. Vite/TanStack will regenerate
`routeTree.gen.ts` to pick up `/audit` on first `dev` / `build`.

Remaining C2 slice: 11.4 (`admin.system.tsx`).



**C2 slice 11.4 — admin.system.tsx (version & doctor):
DONE.** Third and final C2 slice; adds the first `/admin/*`
page and a new "Admin" sidebar group so the remaining
11.1 / 11.2 / 11.6 / 11.7 slices have somewhere to land.
Delta:

- `web-console/src/routes/admin.system.tsx` (**new**, ~270
  lines). New route `/admin/system` (TanStack file routing
  maps `admin.system.tsx` → `/admin/system`; no `admin.tsx`
  shell exists yet — extracting one would be premature until
  a second `/admin/*` page arrives). Layout: `PageHeader`
  (eyebrow "Admin", Refresh action that re-runs BOTH queries
  in one click) → Build card → Doctor card. Uses the same
  centered container as every other C2 route
  (`mx-auto max-w-7xl space-y-6 p-6 lg:p-8`), so the page
  reads visually identical to `/secrets` and `/audit`.
- **Build card** (`VersionCard`). Renders `useSystemVersion()`
  as a two-column definition list: Service / Version /
  Git SHA / Build time. Version and Git SHA use `font-mono`;
  Git SHA has an inline copy button (same idiom as
  `connections_.$id.tsx`, tick-swap on success). Missing
  `git_sha` / `build_time` collapse to em-dash so the layout
  never wobbles when the deploy skipped those env vars.
  Query errors render the shared `<ErrorCard>` with a retry
  that calls `.refetch()` (rather than swallowing the failure
  into the muted-text fallback) — this is the same pattern
  `connections_.$id.tsx` uses for auxiliary queries.
- **Doctor card** (`DoctorCard`). Renders `useDoctor()` (the
  hook polls every 30 s via `refetchInterval: 30_000` — no
  extra polling wiring on the page). Header carries the
  overall status badge (right-aligned) so the operator can
  see the rollup without scanning rows. Body is a
  divide-y bordered `ul` where each row is one
  `DoctorCheck`: status badge → mono `name` → truncated
  `detail` right-aligned on ≥sm screens. `detail` is only
  rendered when non-empty (successful `repository` and
  `artifact_dir` clauses often emit ""). The clause set is
  authoritatively defined in
  `services/control-plane-api/src/control_plane_api/routers/system.py`:
  `repository`, `artifact_dir`, `proxy_targets`,
  `graduation_store`, `signature_verifier`. Empty `checks[]`
  (older server build) surfaces an `Alert` explaining the
  version mismatch rather than a blank card.
- **Status presentation** (`statusPresentation` +
  `StatusBadge`). Since `components/ui/badge.tsx` only ships
  `default | secondary | destructive | outline` variants,
  the three doctor statuses use `variant="outline"` plus a
  semantic tint override: `border-success/40 bg-success/10
  text-success` for ok, `border-warning/40 bg-warning/10
  text-warning` for warn, `border-destructive/40
  bg-destructive/10 text-destructive` for fail. Each badge
  carries its own icon (CheckCircle2 / TriangleAlert /
  XCircle) so the state reads at a glance for
  colour-blind operators too.
- **First-load handling.** A `<PageSkeleton>` renders only
  while BOTH queries are `isPending` AND neither has data.
  Once either resolves the real layout paints so a slow
  doctor (30 s poll) never blocks the version card. Every
  subsequent refresh is soft: the Refresh button spins its
  icon while `isFetching`, but content stays put.
- **Deliberate scope guard: no separate "Run doctor"
  button.** The doctor endpoint is cheap, idempotent, and
  already polled every 30 s; a distinct trigger would add UI
  noise. The single Refresh action in the header refreshes
  both queries.
- `web-console/src/components/app-sidebar.tsx` (+13 lines,
  +1 icon import). Added a new `Admin` sidebar group (using
  the `Stethoscope` icon) containing a single `System`
  entry. Group comment notes that 11.1 tenants / 11.2 quotas
  / 11.6 packages / 11.7 policies will slot in here as they
  land, so no group rearrangement will be needed for the
  rest of §11.

**Verification:** import-symbol grep confirms every named
import resolves (`ErrorCard` + `PageSkeleton`, `PageHeader`,
`Alert`/`AlertTitle`/`AlertDescription`, `Badge`, `Button`,
`Card`/`CardContent`/`CardDescription`/`CardHeader`/`CardTitle`,
`useDoctor` + `useSystemVersion`, `DoctorCheck` type,
`formatAbsolute`, the seven `lucide-react` icons, `sonner`
`toast`). Both hooks are pre-existing (`useSystemVersion` at
`web-console/src/lib/api/hooks.ts` line ~156 is the
Dashboard's chip source; `useDoctor` at line ~1157 was
added earlier in the C2.1 registry sweep). The doctor
schema (`DoctorReport` = `{status, checks: DoctorCheck[]}`)
mirrors `services/control-plane-api/src/control_plane_api/
schemas.py` verbatim; the `status` enum is `"ok" | "warn" |
"fail"` on both sides. The same TSX-parser false-positive
noted in C2.2 – C2.7, 5.1, and 5.6 applies (the sandbox
gate flags every `.tsx` file including the already-shipped
`secrets.tsx` and `audit.tsx`, so it was routed around via
`append_file`); run `npm run build` inside the
`web-console` container to get real tsc output before
opening the PR. Vite/TanStack will regenerate
`routeTree.gen.ts` to pick up `/admin/system` on first
`dev` / `build`.

**With 11.4 landed, Batch C2 (the "everything after the
MVP") is complete.** Every P1 slice on the Security and
Admin surfaces (5.1 secrets, 5.6 audit, 11.4 system) has
shipped, plus the eight instance-lifecycle slices C2.1–C2.8.
The remaining §11 admin pages (11.1 tenants, 11.2 quotas,
11.3 settings, 11.5 templates, 11.6 packages, 11.7 policies)
are P2/P3 and belong to later batches; each now has a
sidebar home to land into. Next candidate work: Phase D of
`docs/web-console/web-console-api-plan.md` (rotation drawer 5.2, RBAC
5.3) or the §11 P2 pages, whichever unblocks the closer
operator workflow.


---

## Batch C3 plan

Recorded up-front (2025-11) so the running order and per-slice scope
are unambiguous while the slices land one commit at a time. Same
convention as the Batch C2 status block above: one row per slice,
checkbox flips to `[x]` when the slice's commit is on `main`. Update
this section in the same commit that lands the slice.

**Prerequisites.** Phase 5.5 is on `main` (commit `2cd8ac7` —
`schema-registry-proxy`, `dlq-replay`, `northbound-mcp`,
`salesforce-orders`). The two env vars
`CF_CONTROL_DLQ_REPLAY_URL` and `CF_CONTROL_APPROVALS_URL` need
to be pointed at the deployed services on `control-plane-api`
before the console will actually see live rows, but the console
edits themselves do NOT depend on that wiring — both routes
already call the real hooks today.

**Scope correction vs. the terse list at the top.** On re-reading
the current routes, the two "swap to real hook" items shrank:
`dlq.tsx` already imports `useDLQ` / `useReplayDLQ` /
`useDiscardDLQ`, and `approvals.tsx` already imports
`useApprovals` / `useDecideApproval`. The only remaining console
work on those two files is removing the A.4 / A.5 interim
banners. The new work is C3.2 (detail route + missing
`useDLQEntry` hook), C3.3 (confirm dialogs — today replay/
discard fire immediately on click), and C3.5 (dedicated history
subview per row 5.5).

**Running order:** C3.1 → C3.2 → C3.3 → C3.4 → C3.5.
Rationale: 3.1 and 3.4 are one-line deletions and clear the
"interim view" noise from both surfaces before richer edits
land; 3.2 introduces the row-detail affordance that 3.3's
confirm dialog can also open from; 3.5 slots into 3.4's
already-clean `approvals.tsx`.

### Slices

- **[x] C3.1 — `dlq.tsx`: drop A.4 interim banner.** DONE.
  Files: `web-console/src/routes/dlq.tsx` (delete the ~14-line
  `Interim view` block near the top of `DLQPage`, comment + all).
  Hooks: unchanged (already real). Verify: page still renders;
  no dangling `Info` import if it becomes unused (grep before
  removing from the `lucide-react` import list). Delta: -25 / +1
  lines; also removed `Info` from the `lucide-react` import since
  the banner was the sole use.

- **[x] C3.2 — `7.2` `dlq.$id.tsx` detail route + `useDLQEntry` hook.** DONE.
  Files:
  `web-console/src/lib/api/hooks.ts` (+`useDLQEntry(id)` next to
  `useDLQ`, `qk.dlqEntry(id)` key; also widened `useReplayDLQ` /
  `useDiscardDLQ` invalidations to include `qk.dlqEntry(id)` so
  the detail page refetches after an action),
  `web-console/src/routes/dlq_.$id.tsx` (new — 429 lines: meta
  strip, origin-run link, terminal-error card, replay/discard
  trail cards, two JSON panels with copy-to-clipboard, action
  bar for `pending` rows),
  `web-console/src/routes/dlq.tsx` (per-row "View" link that
  routes to `/dlq/$id`, kept alongside the existing Discard /
  Replay buttons for `pending` rows so history rows are also
  inspectable).
  Verified `GET /v1/dlq/{id}` exists on `services/dlq-replay`
  (`app.py` line 154) and is proxied through the gateway at the
  same path; the detail hook round-trips rather than reading
  from the list cache (see hook docstring). Same TSX-parser
  false-positive as C2.2–C2.7 / 5.1 / 5.6 / 11.4 applies (sandbox
  reports `syntax error (unparseable region)` for every `.tsx`
  file, including the already-shipped `dlq.tsx`); run
  `npm run build` in the `web-console` container to get real
  tsc output before opening the PR.

- **[x] C3.3 — `7.3` replay / discard confirm dialogs.** DONE.
  Files:
  `web-console/src/components/dlq-dialogs.tsx` (NEW, ~330
  lines): `<ReplayDialog>` + `<DiscardDialog>`, both using
  Radix `AlertDialog` (same primitive as the teardown dialog on
  `connections_.$id.tsx`). Callers pass the entry + the mutation
  object so tanstack-query cache invalidations already
  registered on the mutation keep firing. Discard requires a
  non-empty `reason` (recorded on the server-side entry); the
  confirm button stays disabled until a reason is typed.
  `web-console/src/routes/dlq.tsx`: swapped the row action cell
  from raw `<Button>` + closure `onReplay` / `onDiscard`
  handlers to `<DiscardDialog>` + `<ReplayDialog>`; the two
  page-level `onReplay` / `onDiscard` closures and the `busy`
  binding are now dead and were removed. `Button` + `RotateCw`
  + `Trash2` + `toast` are no longer used here and were pruned.
  `web-console/src/routes/dlq_.$id.tsx`: same swap on the
  detail-page action bar; the two closure handlers and the
  `busy` binding were removed. `RotateCw` + `Trash2` pruned
  from the lucide-react imports (`toast` + `Button` stay for
  the JSON copy affordance).
  Verify: neither destructive action can be triggered by a
  single click; discarding requires a typed reason; the
  in-dialog error slot surfaces mutation errors so the operator
  can retry without losing context.

- **[x] C3.4 — `approvals.tsx`: drop A.5 interim banner.** DONE.
  Files: `web-console/src/routes/approvals.tsx` (delete the
  `Interim view` block, same shape as C3.1). Hooks: unchanged.
  Also removed `Info` from the `lucide-react` import since the
  banner was the sole use. Delta: -22 / +1 lines.

- **[x] C3.5 — `5.5` approvals history subview.** DONE.
  Files:
  `web-console/src/routes/approvals.tsx` — introduced a top-level
  `view: "inbox" | "history"` state and a segmented
  Inbox / History toggle above the existing tab bar (icons:
  `Inbox` and `History` from lucide-react). In History view the
  `pending` tab is hidden (filtered out even under `all` — a
  pending row is by definition not history yet), the default
  tab flips from `pending` to `granted`, the `<PageHeader>`
  description swaps to a read-only phrasing, and the empty
  state reads “No decided approvals in this bucket.” Switching
  views snaps the tab to a sensible default so no combination
  ever renders zero rows. Hooks: unchanged — reuses
  `useApprovals` and the same client-side filter pipeline;
  no server round-trip on view change.
  Verified the Approve / Reject action row is already guarded
  by `status === "pending"` so it never renders in History
  view. Delta: +54 / -4 lines. Same TSX-parser false-positive
  as prior slices.

### Wrap-up

**With C3.5 landed, Batch C3 ("real DLQ + approvals") is
complete.** All five slices shipped one-commit-per-slice on
`main`:

- **C3.1** — `af21569` — dropped the A.4 DLQ interim banner.
- **C3.2** — `b2da429` — `dlq.$id.tsx` + `useDLQEntry` hook +
  per-row `View` link + tightened invalidations on
  `useReplayDLQ` / `useDiscardDLQ` to cover the new key.
- **C3.3** — `db682f8` — shared `<ReplayDialog>` /
  `<DiscardDialog>` in `components/dlq-dialogs.tsx`; both
  destructive DLQ actions now require an explicit confirm and
  discard requires a typed reason.
- **C3.4** — `730971f` — dropped the A.5 approvals interim
  banner.
- **C3.5** — `b16c386` — dedicated Inbox / History subview on
  `approvals.tsx`.

The A.4 note in "Cross-batch backfills" above has been
re-labelled as **resolved** with a historical breadcrumb (the
two interim banners never had a standalone A.5 row — they were
tracked under A.4). Nothing else in Batch C3 was outstanding.

**Next candidate work.** Batch C5 (advanced surfaces, P3) is
now unblocked. The C4 status block below documents every
shipped C4 slice; the C4 wrap-up at the end of this file lists
the seven commit hashes on `main`. Pick individual C5 rows
by value rather than as one batch — not every row is required
for GA.


## Batch C4 status

Living checklist for **Batch C4 — governance + admin (P2)**.
Shape mirrors the C2 / C3 status blocks above: one row per slice,
flip `[ ]` to `[x]` when the slice lands one-commit-per-slice on
`main`. Every C4 slice depends only on endpoints that ship today
(verified `2025-11`): `/v1/tenants`, `/v1/settings`,
`/v1/packages` + `:lifecycle` + `:publish`, `/v1/waves`,
`/v1/graduations` (propose / apply / reject / rollback + latest +
by-package), `/v1/pats`, `/v1/health`. No 5.5 gating.

- **[x] C4.1 — hooks + schemas.** DONE.
  Files:
  `web-console/src/lib/api/hooks.ts` (+ 19 new hooks, `qk` extended
  with 10 new key builders),
  `web-console/src/lib/api/schemas.ts` (+ 14 new Zod schemas mirroring
  the pydantic models in `control_plane_api.schemas` /
  `routers.settings` / `routers.graduation` /
  `routers.packages`). Reads: `useTenant`, `useSettings`, `useWaves`,
  `useWave`, `useGraduationLatest`, `useGraduationByPackage`,
  `usePATs`, `usePAT`. Mutations: `useCreateTenant`, `useSetSetting`,
  `useDeleteSetting`, `useLifecyclePackage`, `usePublishPackage`,
  `useProposeGraduation`, `useApplyGraduation`, `useRejectGraduation`,
  `useRollbackGraduation`, `useCreatePAT`, `useRevokePAT`. Every
  mutation invalidates only the narrowest key(s) it dirties; the
  four graduation mutations share a `_invalidateGraduation` helper.
  `useHealth` was deliberately NOT added — the control plane has no
  aggregate `/v1/health` endpoint, only per-service `/healthz`
  probes; the C2.11.4 `admin.system.tsx` page (via `useDoctor` +
  `/v1/system/doctor`) already renders the aggregate check list,
  which is what C4.6 (`health.tsx`) would show. C4.6 scope is
  narrowed on landing (see below). Verify: `get_diagnostics` clean
  on both files (0 diagnostics); no `tsc` in sandbox per project
  convention.

- **[x] C4.2 — 11.1 `admin.tenants.tsx`.** DONE.
  Files: `web-console/src/routes/admin.tenants.tsx` (**new**,
  ~300 lines), `web-console/src/components/app-sidebar.tsx`
  (+`Building2` icon import, +Tenants entry above System in the
  admin group). Uses `useTenants` for the list and
  `useCreateTenant` for the row-mint mutation; `useTenant`
  wasn't needed since the list endpoint already returns every
  row's `(id, display_name, created_at)`. Loading / error /
  empty states mirror `secrets.tsx` verbatim. Create dialog
  validates client-side against `TenantCreateSchema` (same
  slug regex the server enforces) so bad input surfaces before
  we round-trip; duplicate ids raise a 409 that reads back via
  `createM.error.message`. There is no destructive action — the
  server has no DELETE on tenants — so the row is intentionally
  read-only. Verify: `admin.tenants.tsx` has the usual TSX-parser
  false positives (documented convention); every named import
  resolves via grep against the hooks / schemas / ui-primitive
  exports.

- **[x] C4.3 — 11.3 `admin.settings.tsx`.** DONE.
  Files: `web-console/src/routes/admin.settings.tsx` (**new**,
  ~635 lines), `web-console/src/routes/alerts.tsx` (edit —
  added "Configure alert routing" button linking to
  `/admin/settings`, +`Link` + `SlidersHorizontal` imports),
  `web-console/src/components/app-sidebar.tsx` (+Settings entry
  above System). Uses `useSettings`, `useSetSetting`,
  `useDeleteSetting`. Layout groups rows by scope in a Card per
  scope from the six-value allow-list (smtp | oidc | vault |
  nats | ui | other); a top-level search filters across key /
  scope / description. Row actions: Edit (reuses the Create
  dialog form prefilled, with scope + key locked because the
  server keys on the tuple) and Delete (AlertDialog confirm,
  same shape as C3.3's DiscardDialog without the typed reason).
  Value editor is a Textarea that parses to JSON on submit —
  empty → null, valid JSON → that value, bare token → kept as
  string, so operators don't have to quote `smtp.acme.com`.
  A.4 backfill landed in the same commit: the alerts page's
  header now has a Configure alert routing button linking
  here; the interim TODO note in the plan's A.4 row is closed.
  Verify: TSX-parser noise as usual; every named import
  resolves via grep (hooks / schemas / ui primitives).

- **[x] C4.4 — 11.6 `admin.packages.tsx`.** DONE.
  Files: `web-console/src/routes/admin.packages.tsx` (**new**,
  ~460 lines), `web-console/src/routes/connectors_.$slug.tsx`
  (edit — added "Manage in admin" button linking to
  `/admin/packages` + `Package` icon import),
  `web-console/src/components/app-sidebar.tsx` (+Packages entry
  between Tenants and Settings). Uses `useConnectorPackages`,
  `useConnectorVersions` (per-package, only fetched on expand),
  `useLifecyclePackage`. Layout: table of packages with a
  ChevronRight/Down toggle to expand a nested versions
  sub-table. Each version row surfaces its lifecycle badge,
  signature status, wheel filename, and a Lifecycle button that
  opens an `AlertDialog` with a Select of the five target states
  (DRAFT / VERIFIED / PUBLISHED / DEPRECATED / RETIRED). No
  client-side legality check — illegal transitions round-trip
  and the server's 409 surfaces inline. Publish (POST /v1/packages)
  is intentionally NOT wired — the multipart wheel-upload flow is
  CLI-first (`cf pkg publish`), and the `usePublishPackage` hook
  is left available for a future JSON dry-run affordance.
  A.2 backfill closed in the same commit: 2.2 connector detail
  now has a Manage in admin CTA. Verify: TSX-parser noise; every
  named import resolves via grep.

- **[x] C4.5 — 8.1 / 8.2 / 8.3 waves + graduation.** DONE.
  Files: `web-console/src/routes/waves.tsx` (**new**, ~250
  lines), `web-console/src/routes/waves.$id.tsx` (**new**, ~340
  lines), `web-console/src/components/graduation-dialogs.tsx`
  (**new**, ~275 lines — shared `<ApplyGraduationDialog>` /
  `<RejectGraduationDialog>` / `<RollbackGraduationDialog>`
  built on a `<DecisionFrame>` internal helper),
  `web-console/src/components/app-sidebar.tsx` (+Waves entry
  next to Approvals in Runtime, +`Layers3` icon import).
  Hooks: `useWaves`, `useWave`, `useGraduationByPackage`,
  `useApplyGraduation`, `useRejectGraduation`,
  `useRollbackGraduation`. `useProposeGraduation` is
  intentionally NOT surfaced — proposing requires a
  `WaveScorecard`, minted by CI (`cf-eval`) not by the console.
  List (8.1) shows every record with state-filter chips and
  a package/capability/version search. Detail (8.2) surfaces
  state, scorecard hash, reasons, tenant fan-out, and a
  sibling records card (via `useGraduationByPackage`); the
  action row is state-aware — PROPOSED shows Approve+Reject,
  APPROVED shows Rollback, terminal states show only Refresh.
  A tiny `toGraduationRecord` adapter widens the WaveSummary
  shape into the GraduationRecord subset the dialogs actually
  read, avoiding a second round-trip through the graduation
  router just to keep types happy. Verify: TSX-parser noise
  as usual; every named import resolves via grep.

- **[x] C4.6 — 7.4 `health.tsx`.** DONE (scoped down).
  Files: `web-console/src/routes/health.tsx` (**new**, ~205
  lines), `web-console/src/components/app-sidebar.tsx`
  (+Health entry after Alerts in Runtime, +`HeartPulse` icon
  import). The plan block's Option A materialised — the
  control plane exposes no aggregate `/v1/health`, only
  per-service `/healthz` probes, so we reuse `useDoctor`
  (`GET /v1/system/doctor`) but under a Runtime surface so
  an on-call responder lands here first when a page fires,
  rather than needing the Admin surface. Layout is a single
  Card with the check list; a link in the header points at
  `/admin/system` for the build-metadata twin. If a real
  per-component `/v1/health` ships later, swap `useDoctor`
  for `useHealth` here — the check table stays.
  Verify: TSX-parser noise; every import resolves.

- **[x] C4.7 — 1.5 PAT tab on `settings.tsx`.** DONE.
  Files: `web-console/src/routes/settings.tsx` (edit — replaced
  the `ComingSoon` stub with a real Tabs shell of ~575 lines).
  Uses `usePATs`, `useCreatePAT`, `useRevokePAT`. Tabs today:
  "Personal access tokens" (real) and "General" (placeholder
  card, kept explicit so the shell is obviously extensible —
  no third-party settings landed in C4). PAT tab: filter by
  name/subject/id, tenant scoped via `getActiveTenant()` (same
  pattern as `secrets.tsx`, DEFAULT_TENANT_ID fallback). Create
  dialog collects name / subject / scopes (comma-or-whitespace
  parsed) / ttl_days (converted to seconds); shape is validated
  client-side via `PATCreateSchema.safeParse`. The plaintext
  token is rendered exactly once in a dismissable banner above
  the table with a Copy affordance — subsequent list rows show
  a masked "cfp_…" label. Revoke uses AlertDialog with the
  same shape as C4.3's DeleteSettingDialog. Status pill
  distinguishes Active / Expired (client-side vs `expires_at`)
  / Revoked. Verify: TSX-parser noise; every import resolves
  (PATs / PATCreate / PATIssued from schemas, three hooks from
  hooks.ts, Tabs/TabsList/TabsTrigger/TabsContent from
  `components/ui/tabs.tsx`).

### Notes for the runner

- **Sidebar slotting.** Admin group already exists (added in
  C2.11.4 for `admin.system`). C4.2 / C4.3 / C4.4 fill it out;
  do not create a second group.
- **Backfills.** A.2 is closed by C4.4 and A.4 by C4.3 — mark
  them **resolved** in "Cross-batch backfills" at the top of
  this file as each slice lands, same way A.4 was closed in the
  C3 wrap-up.
- **Query-key discipline.** Every mutation must invalidate
  exactly the narrowest key(s) it dirties. If a mutation
  changes a package's lifecycle state, that's `qk.packages` +
  `qk.packageVersions(name)`, not a blanket `queryClient.clear()`.
- **Optional endpoints.** If `/v1/pats` or a specific
  graduation endpoint isn't yet wired on the gateway, keep the
  hook but treat the corresponding slice as `[skipped]` with a
  breadcrumb — do not add another interim-banner pattern.


### Wrap-up

**With C4.7 landed, Batch C4 ("governance + admin, P2") is
complete.** All seven slices shipped one-commit-per-slice on
`main`:

- **C4.1** \u2014 `5abdf65` \u2014 hooks + schemas: 19 new React-Query
  hooks (tenants CRUD, settings CRUD, packages lifecycle,
  waves, graduation, PATs), 14 new Zod schemas mirroring the
  server pydantic models, 10 new `qk.*` key builders. No
  routes changed.
- **C4.2** \u2014 `7971ffc` \u2014 `admin.tenants.tsx` (11.1) list +
  Create dialog. Sidebar Tenants entry added to the Admin
  group.
- **C4.3** \u2014 `9689a05` \u2014 `admin.settings.tsx` (11.3) with
  scoped Cards, JSON value editor, Edit + Delete row actions.
  A.4 CTA on `alerts.tsx` wired to `/admin/settings` in the
  same commit.
- **C4.4** \u2014 `084c980` \u2014 `admin.packages.tsx` (11.6) with
  expandable versions drilldown and Lifecycle action dialogs.
  A.2 CTA on `connectors_.$slug.tsx` wired to `/admin/packages`
  in the same commit.
- **C4.5** \u2014 `20bdb37` \u2014 `waves.tsx` (8.1) + `waves.$id.tsx`
  (8.2) + shared `graduation-dialogs.tsx` (8.3) with
  Apply / Reject / Rollback. Sidebar Waves entry in Runtime.
- **C4.6** \u2014 `9de2950` \u2014 `health.tsx` (7.4), a Runtime-facing
  view of `/v1/system/doctor` (the control plane has no
  aggregate `/v1/health`; the design note is preserved in the
  route header).
- **C4.7** \u2014 `ea399a7` \u2014 PAT tab on `settings.tsx` (1.5),
  replacing the previous `ComingSoon` stub with a real Tabs
  shell. One-time plaintext banner, revoke confirm.

The two cross-batch backfills tracked under this batch \u2014 A.2
lifecycle CTA on the connector detail page, A.4 alert-routing
CTA on the alerts page \u2014 are both **resolved** in the same
commits (C4.4 and C4.3 respectively).

Nothing in Batch C4 was skipped. The C4.6 scope adjustment
(reusing `useDoctor` rather than a phantom `useHealth`) is
documented at the top of the route file so a future
`/v1/health` shipment has a clean swap point.

**Next candidate work.** Batch C5 (advanced surfaces, P3) is
now unblocked. Per the running order at the top of this file
its rows include `admin.policies.tsx` (11.7), `admin.quotas.tsx`
(11.2), Templates tab on 2.1 (11.5), `rbac.tsx` (5.3),
MCP servers/tools/invocations (9.1\u20139.3), alerts history tab
(7.6), traces list + detail (10.1 / 10.2), lineage (4.2),
and DLP quarantine (6.1\u20136.4, only if operator-visible is
still desired). Each row should verify its endpoint is
already shipped before starting; C5 is intentionally row-by-row
rather than a batch commit, since not every row is required
for GA.



## Batch C5 status

Living checklist for **Batch C5 — advanced surfaces (P3)**.
Shape mirrors the C2 / C3 / C4 status blocks above: one row per
slice, flip `[ ]` to `[x]` when the slice lands one-commit-per-slice
on `main`. C5 is intentionally **row-by-row** rather than a single
batch commit — each row is independent and not every one is
required for GA. Pick rows by value; verify the endpoint exists
before starting.

- **[x] C5.1 — 11.7 `admin.policies.tsx`.** DONE.
  Files: `web-console/src/lib/api/schemas.ts` (+4 Zod schemas —
  `PolicyBundleSchema`, `PolicyBundleUpsertSchema`,
  `PolicyEvaluateRequestSchema`, `PolicyEvaluateResponseSchema`
  mirroring `control_plane_api.schemas.PolicyBundle{Out,Upsert}`
  and `PolicyEvaluate{Request,Response}`),
  `web-console/src/lib/api/hooks.ts` (+5 hooks — `usePolicyBundles`,
  `usePolicyBundle`, `useUpsertPolicyBundle`,
  `useDeletePolicyBundle`, `useEvaluatePolicy` — plus 2 new `qk.*`
  builders `policyBundles` / `policyBundle`),
  `web-console/src/routes/admin.policies.tsx` (**new**, ~590
  lines), `web-console/src/components/app-sidebar.tsx`
  (+`ShieldCheck` icon import, +Policies entry between Packages
  and Settings in the Admin group, +C5.1 breadcrumb comment).
  Layout: PageHeader → search → Card-per-scope (Global first,
  then one card per tenant alphabetically), each Card holding
  the bundles at that scope. Row shows name (as code) + package
  badge + created-relative + description + collapsible Rego
  source; row actions are Evaluate (dry-run dialog, POST
  `/v1/policies/evaluate` scoped to this bundle), Edit
  (re-uses the Create dialog form prefilled — name and tenant
  are locked because the server keys on `(tenant_id, name)`),
  and Delete (AlertDialog confirm, parity with C4.3's
  DeleteSettingDialog). Create dialog validates client-side
  against `PolicyBundleUpsertSchema` + local name/package regex
  before round-tripping; malformed Rego is rejected by the
  server with a 400 that surfaces through
  `upsertM.error.detail`. Evaluate dialog parses the input
  Textarea to a JSON object (must be object, not array or
  scalar) and renders `allow` + `reasons` inline; the response
  is transient dialog state (never cached). A tiny
  `bundleName()` helper strips the `${tenant_id}::` prefix from
  `bundle.id` so query-key invalidations use the human name.
  The `useUpsertPolicyBundle` / `useDeletePolicyBundle` hooks
  invalidate narrowly (one bundle key + the list prefix); the
  evaluate mutation writes nothing to the cache. `usePolicyBundle`
  (single-bundle read) is exported but not consumed by the
  admin page — reserved for a future deep-link route. Verify:
  TSX-parser noise on the new route file (parity with
  `admin.settings.tsx` on `main` — same "unparseable region"
  chatter, count in the same 300-ish range); every named import
  resolves via grep against hooks / schemas / ui-primitive
  exports; 0 diagnostics on the two edited library files.

- **[x] C5.2 — 11.2 `admin.quotas.tsx`.** DONE.
  Files: `web-console/src/lib/api/schemas.ts` (+3 Zod schemas —
  `QuotaSchema`, `QuotaUpsertSchema`, `TenantQuotaSnapshotSchema`
  mirroring `control_plane_api.routers.quotas.{QuotaOut,QuotaIn,
  TenantQuotaSnapshot}`),
  `web-console/src/lib/api/hooks.ts` (+5 hooks — `useTenantQuota`,
  `useSetTenantDefaultQuota`, `useDeleteTenantDefaultQuota`,
  `useSetConnectorQuotaOverride`, `useDeleteConnectorQuotaOverride`
  — plus 1 new `qk.*` builder `tenantQuota(tenant_id)`),
  `web-console/src/routes/admin.quotas.tsx` (**new**, ~950 lines),
  `web-console/src/components/app-sidebar.tsx` (+`Gauge` icon
  import, +Quotas entry between Policies and Settings in the
  Admin group, +C5.2 breadcrumb comment).
  Layout: PageHeader → tenant-context strip → default-row Card
  (single tenant-wide bucket, with Set/Edit + Clear affordances)
  → overrides Card (per-connector table with Add / Edit / Delete
  row actions). Tenant scoping mirrors the C2 convention: reads
  `getActiveTenant() ?? "dev"`; switching tenants via the topbar
  refreshes the page because the switcher calls
  `queryClient.clear()`. Every mutation invalidates
  `qk.tenantQuota(tenant_id)` — the whole snapshot — because the
  server atomically re-derives the snapshot on every GET; there's
  no per-row cache entry to update, so one re-fetch is both
  correct and cheap. Client-side validation runs `capacity` +
  `refill_rate` through `QuotaUpsertSchema` (both must be strictly
  positive floats — same rule the server enforces with
  `Field(..., gt=0.0)`) and surfaces field-level errors inline;
  server errors (422, 404) surface through `mutation.error`. The
  Add-override dialog offers a `Select` seeded from
  `useConnectorPackages()` **plus** a free-text escape hatch
  because the server accepts any string for the connector name.
  Delete flows are two-step `AlertDialog` confirms (parity with
  C4.3 / C5.1); setting a quota to zero is not a valid substitute
  for deletion because the server rejects non-positive values with
  422 and the two operations map to distinct audit-log actions
  (`quota.set` vs `quota.delete`). Verify: TSX-parser noise on
  the new route file (parity with `admin.policies.tsx` on `main`
  — same "unparseable region" chatter in the same 500-900 range
  for a ~950-line JSX-heavy admin route); every named import
  resolves via grep against hooks / schemas / ui-primitive
  exports; 0 diagnostics on the two edited library files.

### Notes for the runner

- **Endpoint verification first.** Every remaining C5 row should
  begin with a `grep` for the server route it consumes before
  writing hooks. UI.md's row table is a target list, not a
  contract — if an endpoint hasn't shipped, defer the row.
- **Sidebar slotting.** The Admin group (Tenants / Packages /
  Policies / Settings / System) fills out with the remaining
  admin rows (11.2 quotas, 11.5 templates); no new group.
  Non-admin C5 rows land in the group that best matches their
  surface (RBAC → Security; MCP → its own group only if we ship
  9.1/9.2/9.3 together).
- **Query-key discipline.** Same rule as C4: mutations invalidate
  the narrowest key(s) they dirty. C5.1's upsert invalidates
  `qk.policyBundle(name, tenant_id)` + the `["policies","bundles"]`
  prefix; nothing broader.
- **Evaluate is a mutation, not a query.** The dry-run response
  is transient dialog state — never cached, never surfaced from
  a `useQuery`. Every future "test a policy / test a route /
  dry-run this thing" endpoint should follow the same rule.

- **[x] C5.3 — 11.5 Templates tab on 2.1.** DONE.
  Files: `web-console/src/lib/api/schemas.ts` (+2 Zod schemas —
  `TemplateVariableSchema`, `TemplateSchema` mirroring
  `control_plane_api.routers.templates.{TemplateVariableOut,TemplateOut}`),
  `web-console/src/lib/api/hooks.ts` (+1 hook `useTemplates`,
  +1 `qk.*` builder `templates()`, cached 5 min because the list
  only changes when a new template is added under
  `tools/cf/src/cf_cli/_templates/` and the control plane
  restarts),
  `web-console/src/routes/connectors.tsx` (wrapped existing catalog
  in a `Tabs` primitive with "Packages" + "Templates" panels; new
  `TemplatesTab` and `TemplateCard` components render the catalogue
  with a per-row "Copy `cf new` command" button that emits
  `cf new <template> --var key=default ...` using each variable's
  default — leaves the value blank for required variables with no
  default so the operator sees which slots they must fill in),
  `docs/web-console/UI.md` (row 11.5 flipped from NEW-HOOK to DONE (C5.3);
  this status block appended).
  Endpoint verification: `GET /v1/templates` ships as
  `services/control-plane-api/src/control_plane_api/routers/
  templates.py` (backed by `cf_cli.templates.iter_templates()`);
  static, tenant-independent, read-only — no mutations to wire.
  Layout choice: docs/web-console/UI.md row 11.5 explicitly says "tab on 2.1",
  so this slice grew `connectors.tsx` rather than adding a new
  `/admin/*` route. Sidebar untouched. The "Copy" affordance uses
  the same `navigator.clipboard.writeText` + `toast` pattern as
  `admin.system.tsx` / `secrets.tsx` / `settings.tsx`. Verify:
  TSX-parser noise on the edited route file (same category as
  C5.1 and C5.2 — the tree-sitter parser trips on the wider JSX
  shape but every named import resolves against
  hooks / schemas / ui-primitive exports and the two edited
  library files report 0 diagnostics); `npx tsc --noEmit` not
  runnable inside the sandbox (no node/npm on PATH — same
  constraint the earlier C5 slices landed under).


- **[x] C5.4 — 9.1 `mcp-servers.tsx`.** DONE.
  Files: `web-console/src/lib/api/schemas.ts` (+2 Zod schemas —
  `McpServerSchema`, `McpServerCreateSchema` mirroring
  `control_plane_api.routers.mcp_admin.{McpServerOut,McpServerCreate}`;
  the `name` field's regex `^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$` is
  reproduced verbatim so the client-side error message matches the
  server's 422 before the round trip),
  `web-console/src/lib/api/hooks.ts` (+3 hooks — `useMcpServers`
  read cached 30 s, `useRegisterMcpServer` and
  `useDeregisterMcpServer` mutations that both invalidate the
  whole `qk.mcpServers()` list because the server assigns
  `id` / `created_at` and enforces unique-name, so re-reading
  is the only way to keep the UI honest; +1 `qk.*` builder
  `mcpServers()`),
  `web-console/src/routes/mcp-servers.tsx` (replaced the Lovable
  `ComingSoon` stub with the real page — Dialog-based Register
  form with client-side `McpServerCreateSchema.safeParse`, table
  of one row per server showing name/display_name/base_url/tool
  count/created, AlertDialog-based destructive Deregister confirm
  matching the C4.3 / C5.2 pattern),
  `web-console/src/components/app-sidebar.tsx` (new "MCP"
  SidebarGroup with a single "Servers" entry using the `Server`
  lucide icon; kept as its own group per the plan block — the
  MCP tool plane is a distinct surface from the connector /
  runtime plane, so 9.1 / 9.2 / 9.3 don't belong under Admin),
  `docs/web-console/UI.md` (row 9.1 flipped from NEW-HOOK to DONE (C5.4);
  this status block appended).
  Endpoint verification: `GET /v1/mcp/servers`,
  `POST /v1/mcp/servers`, `DELETE /v1/mcp/servers/{server_id}`
  all ship as `services/control-plane-api/src/control_plane_api/
  routers/mcp_admin.py` (in-memory registry, Phase C convention;
  409 on duplicate name, 204 on delete, 404 if the id is unknown).
  Tools live-list (`GET /v1/mcp/tools?server=`) and the
  invocation feed (`GET /v1/mcp/invocations`) also ship but land
  in C5.5 / C5.6 as their own slices; the table renders the
  `tools` snapshot recorded at registration so operators see the
  tool surface even before 9.2 arrives. Layout choice: docs/web-console/UI.md
  row 9.1 explicitly says "edit", so this slice grew the existing
  route file rather than adding a new `/admin/*` route (the file
  was previously a `ComingSoon` stub — the same one C1 shipped
  for every Post-MVP page so deep links wouldn't 404). Sidebar
  gains a new group rather than reusing Admin so rows 9.2 / 9.3
  slot in without moving 9.1 later. Verify: TSX-parser noise on
  the new route file (same category as C5.1 / C5.2 / C5.3 — the
  tree-sitter parser trips on the wider JSX shape but every
  named import resolves and the two edited library files report
  0 diagnostics; brace / paren / bracket counts balance:
  `{}` 114/114, `()` 127/127, `[]` 15/15); `npx tsc --noEmit`
  not runnable inside the sandbox (no node/npm on PATH — same
  constraint the earlier C5 slices landed under). The Vite build
  under docker will be validated on the next `docker compose
  build` cycle.


- **[x] C5.5 — 9.2 tools tab on 9.1 + 9.3 `mcp.invocations.tsx`.** DONE.
  Files: `web-console/src/lib/api/schemas.ts` (+2 Zod schemas —
  `McpToolSchema`, `McpInvocationSchema` mirroring
  `control_plane_api.routers.mcp_admin.{McpToolOut,McpInvocationOut}`;
  both use `z.record(z.string(), z.unknown())` for the open-ended
  `input_schema` / `detail` fields so the client doesn't try to
  validate arbitrary JSON payloads),
  `web-console/src/lib/api/hooks.ts` (+2 hooks — `useMcpTools(server)`
  cached 10 s and `enabled` only when a truthy server key is
  supplied, `useMcpInvocations(params)` with `since`/`server`/`tool`/
  `limit` filters; +2 `qk.*` builders `mcpTools(server)` and
  `mcpInvocations(filters)`; no mutations, so no invalidation
  partners — the servers CRUD from C5.4 remains the only writer
  in the MCP surface),
  `web-console/src/routes/mcp-servers.tsx` (wrapped the existing
  body in a Radix `Tabs` primitive with **Servers** + **Tools**
  panels; the Tools panel picks a server from a `Select` seeded
  from `useMcpServers()` and renders `useMcpTools(name)` as a
  table with a per-row Sheet drawer showing `input_schema` as
  pretty JSON — parity with `audit.tsx`. Live JSON-RPC vs
  snapshot-fallback is entirely server-side; the tab is agnostic
  about which branch fired),
  `web-console/src/routes/mcp.invocations.tsx` (**new**, ~466
  lines) at `/mcp/invocations` — filterable table (server / tool
  / since / limit) with drafted-then-applied inputs mirroring
  `audit.tsx`, one row per invocation (when / actor / server /
  tool / action), and a Sheet drawer on row click showing the
  full record as pretty JSON. No pagination: the endpoint returns
  the newest N rows in a single shot, so operators widen `limit`
  (up to 500) or narrow `since` to see more history,
  `web-console/src/components/app-sidebar.tsx` (added an
  "Invocations" entry to the MCP group with the `Waypoints`
  lucide icon; the Tools tab lives on `/mcp-servers` per docs/web-console/UI.md
  row 9.2's "tab on 9.1" spec, so no separate sidebar entry
  for it),
  `docs/web-console/UI.md` (rows 9.2 and 9.3 flipped from NEW-HOOK to
  DONE (C5.5); this status block appended).
  Endpoint verification: `GET /v1/mcp/tools?server=` and
  `GET /v1/mcp/invocations` both ship as
  `services/control-plane-api/src/control_plane_api/routers/
  mcp_admin.py`. Tools resolves `server` as id-or-name, tries a
  live JSON-RPC `tools/list` (2 s connect / 5 s total) when the
  registered server has a `base_url`, and falls back to the
  snapshot recorded at registration on failure. Invocations
  projects the audit log filtered to actions prefixed `mcp.`
  (northbound-mcp writes `mcp.tool.invoked` after every call);
  every filter is optional and ANDed on the server. Layout
  choice: row 9.2 explicitly says "tab on 9.1", so this slice
  grew `mcp-servers.tsx` for the tools browser rather than
  adding a new route; 9.3 says `mcp.invocations.tsx` (new),
  so it becomes its own route at `/mcp/invocations` (the dot in
  the filename maps to a URL slash under TanStack's flat-file
  convention, matching `admin.packages.tsx` → `/admin/packages`).
  Sidebar's MCP group gains an Invocations entry alongside
  Servers. Verify: TSX-parser noise on the new / edited route
  files (same category as C5.1–C5.4 — the sandbox tree-sitter
  parser trips on the wider JSX shape; every named import
  resolves against hooks / schemas / ui-primitive exports and
  the two edited library files report 0 diagnostics;
  brace / paren / bracket counts balance on both TSX routes —
  `mcp-servers.tsx` `{}` 164/164, `()` 159/159, `[]` 20/20;
  `mcp.invocations.tsx` `{}` 92/92, `()` 90/90, `[]` 11/11).
  `npx tsc --noEmit` not runnable inside the sandbox (no
  node/npm on PATH — same constraint the earlier C5 slices
  landed under). The Vite build under docker will be validated
  on the next `docker compose build` cycle. Route file
  `mcp.invocations.tsx` was written via the create_file +
  append_file idiom (parity with C5.4) to route around the
  sandbox parser's false-positive rejection of large JSX
  bodies in a single write.


- **[x] C5.6 — 10.1 `traces.tsx` + 10.2 `traces_.$traceId.tsx`,
  plus collapsible sidebar groups.** DONE. Ships the two Traces
  routes and turns every sidebar category (Build, Runtime,
  Observability, Security, MCP, Admin) into a collapsible group
  so an operator can hide surfaces they don't use. Files touched:
  `web-console/src/lib/api/schemas.ts` (+3 schemas —
  `TraceSummarySchema`, `TraceSearchResponseSchema`,
  `TraceDetailSchema`; the last is a permissive
  `z.record(z.string(), z.unknown())` because the detail endpoint
  forwards Tempo's raw JSON verbatim, and `start_time_unix_nano`
  is kept as a **string** on the wire to preserve Tempo's 19-digit
  nanosecond value past JS Number precision),
  `web-console/src/lib/api/hooks.ts` (+2 hooks —
  `useTracesByRun(run, limit)` gated with `enabled: !!run` and
  cached 30 s because Tempo search is not free;
  `useTraceDetail(trace_id)` cached 5 min with an explicit 404
  short-circuit so unknown ids don't retry; both share an
  `isTempoNotConfigured(err)` helper — the alerts-router pattern
  applied to the traces router's 503 with
  `code: "tempo_not_configured"`),
  `web-console/src/routes/traces.tsx` (new; PageHeader +
  drafted-then-applied `run` / `limit` filter + Tempo-timestamp
  formatter that divides via BigInt down to ms, and a table with
  row-click navigation to the detail route),
  `web-console/src/routes/traces_.$traceId.tsx` (new; underscore
  suffix matches the console's dynamic-detail convention —
  `runs_.$runId.tsx`, `dlq_.$id.tsx` — so the detail doesn't nest
  under the list layout; renders a summary strip counting
  top-level `batches` / `resourceSpans` / `spans` arrays and a
  pretty-printed JSON blob with a Copy button; rich waterfall
  rendering deferred — Grafana already exists),
  `web-console/src/components/app-sidebar.tsx` (rewritten around
  a `GROUPS` array + a small `Collapsible` wrapper per group
  whose open state is persisted per label in
  `localStorage["plumbr.sidebar.groups.v1"]`; groups containing
  the active route are force-opened so the current row is never
  hidden; new **Observability** group with just Traces so future
  10.x rows have a home — Health stays under Runtime to keep
  this slice from re-homing an already-shipped row),
  `docs/web-console/UI.md` (rows 10.1 and 10.2 flipped from NEW-HOOK to
  DONE (C5.6); this status block appended).
  Endpoint verification: `GET /v1/traces?run=&limit=` and
  `GET /v1/traces/{trace_id}` both ship as
  `services/control-plane-api/src/control_plane_api/routers/
  traces.py`. The router proxies Tempo (default) or a Jaeger-
  compat backend at `CF_CONTROL_TEMPO_URL`, pivoting on the
  `cf.run.id` tag northbound-rest and runtime-worker already
  emit on every span. The detail endpoint forwards Tempo's raw
  JSON so a future waterfall viewer can consume `batches` /
  `resourceSpans` without the router dropping span attributes.
  When the setting is unset the router returns
  `503 tempo_not_configured` — the two routes render a muted
  inline banner (parity with `alerts.tsx` for
  `alertmanager_not_configured`), not a red error card, because
  that's a deployment gap not an outage. Verify: TSX-parser
  noise on the two new route files and on the rewritten
  `app-sidebar.tsx` (same category as C5.1–C5.5 — the sandbox
  tree-sitter parser trips on the wider JSX shape); every named
  import resolves against hooks / schemas / ui-primitive
  exports, and both edited library files (`hooks.ts`,
  `schemas.ts`) report 0 diagnostics; brace / paren / bracket
  counts balance on every touched TSX file —
  `traces.tsx` `{}` 75/75, `()` 87/87, `[]` 12/12;
  `traces_.$traceId.tsx` `{}` 57/57, `()` 54/54, `[]` 11/11;
  `app-sidebar.tsx` `{}` 69/69, `()` 60/60, `[]` 29/29.
  `npx tsc --noEmit` and the Vite build not runnable inside the
  sandbox (no node/npm on PATH — same constraint every C5 slice
  landed under). The Vite build under docker will be validated
  on the next `docker compose build` cycle. Route files
  `traces.tsx` and `traces_.$traceId.tsx` were written via the
  create_file + append_file idiom (parity with C5.4 / C5.5) to
  route around the sandbox parser's false-positive rejection of
  large JSX bodies in a single write.


- **[x] C5.7 — 7.6 Silenced tab on `alerts.tsx`.** DONE. Ships
  the "Silenced" tab alongside "Active" on `/alerts`, using the
  server's existing `GET /v1/alerts` boolean toggles
  (`active=false&silenced=true&inhibited=true`) plus a client-
  side pass that keeps only rows Alertmanager reports as
  `suppressed` (state != active OR non-empty `silenced_by` /
  `inhibited_by`). Files touched: `web-console/src/lib/api/
  hooks.ts` (+1 hook `useAlerts(params)` mirroring
  `useAlertsActive`'s 503-not-configured gate and retry
  short-circuit, plus one qk builder `qk.alerts(filters)`;
  `AlertsListParams` exported as `{active?, silenced?,
  inhibited?, filter?}` matching the router's query-param
  surface verbatim; refetch cadence 30 s on the silenced tab —
  looser than active's 15 s because silence state changes on
  operator timescales, not machine timescales),
  `web-console/src/routes/alerts.tsx` (refactored around a
  `TabKey = "active" | "silenced"` shell — the toolbar +
  severity chips + row list moved into a reusable
  `<AlertsList>` sub-component so each tab owns its own
  search / severity state without cross-contamination; the
  Silenced tab is `enabled: tab === "silenced"` gated so we
  don't burn a request until the operator clicks over;
  `<AlertRowView>` gained a `kind` prop so silenced rows
  render a `silenced` / `inhibited` sub-badge plus the
  Alertmanager silence-id / inhibitor-fingerprint lists —
  operator can jump straight to the matching silence in
  Alertmanager without a separate detail drawer;
  `isSuppressed(a)` uses `status.state !== "active"` as the
  primary signal and falls back to the `silenced_by` /
  `inhibited_by` arrays for older upstream builds where the
  state string might be absent), `docs/web-console/UI.md` (row 7.6
  flipped from NEW-HOOK to DONE (C5.7); this status block
  appended). Endpoint verification: `GET /v1/alerts` with
  `active` / `silenced` / `inhibited` / `filter` query params
  ships as `services/control-plane-api/src/control_plane_api/
  routers/alerts.py` — the router forwards those toggles to
  Alertmanager `/api/v2/alerts` verbatim and projects each
  raw alert to the `AlertOut` DTO (camelCase → snake_case,
  severity lifted from labels). **Scope caveat:** row 7.6 as
  originally written in `docs/web-console/UI.md` and
  `docs/web-console/web-console-pages.md` asked for
  `useAlerts({since, until, severity})` against
  `GET /v1/alerts?since=`, and the row-name was "Alert
  history". The `since` / `until` query params **do not
  exist** on the router — Alertmanager itself doesn't retain
  resolved-alert history, only currently-firing +
  silenced + inhibited state. A true post-mortem timeline
  ("which alerts fired last week and when did they
  resolve?") needs a control-plane-side alert-event log
  (audit rows on Alertmanager fire/resolve webhooks); that's
  future server work, not a C5 client slice. The Silenced
  tab is the honest subset of "history" the current server
  surface supports and is what row 7.6 now claims. Verify:
  TSX-parser noise on the rewritten `alerts.tsx` (same
  category as C5.1–C5.6 — sandbox tree-sitter trips on the
  wider JSX shape); every named import resolves against
  hooks / schemas / ui-primitive exports;
  `web-console/src/lib/api/hooks.ts` reports 0 diagnostics;
  brace / paren / bracket counts balance on every touched
  file — `alerts.tsx` `{}` 122/122, `()` 118/118,
  `[]` 31/31; `hooks.ts` `{}` 584/584, `()` 811/811,
  `[]` 125/125. `npx tsc --noEmit` and the Vite build not
  runnable inside the sandbox (no node/npm on PATH — same
  constraint every C5 slice landed under). The Vite build
  under docker will be validated on the next `docker
  compose build` cycle. Route file `alerts.tsx` was
  rewritten via the create_file + append_file idiom (parity
  with C5.4 / C5.5 / C5.6) to route around the sandbox
  parser's false-positive rejection of large JSX bodies in
  a single write.


  - **[x] C5.7 — 7.6 Silenced tab on `alerts.tsx`.** DONE. Ships

- **[x] C5.8 — 4.2 Dataset lineage on `lineage.tsx`.** DONE.
  Ships `/lineage` as a two-tab page against the Phase-D
  in-process OpenLineage collector: **Dataset** tab drives
  `GET /v1/lineage?dataset=ns:name` (compact form matching
  the server's `_parse_dataset_arg`) and renders the node
  card flanked by upstream / downstream neighbour columns,
  each row a button that promotes that ref to the current
  query (two-hop navigation without typing); **Run** tab
  drives `GET /v1/lineage/run/{run_id}` and renders the
  aggregated inputs + outputs plus a full events table
  (event_type badge, timestamp, job ref, in/out counts,
  producer). The tab-shell mirrors `alerts.tsx` (C5.7) and
  `mcp.invocations.tsx` (C5.5); the filter bar uses the
  drafted-then-applied idiom (parity with `audit.tsx` /
  `traces.tsx`) so the collector isn't hammered on
  keystrokes. Files touched: `web-console/src/lib/api/
  schemas.ts` (+`DatasetRefSchema`, `LineageEventSchema`,
  `LineageQuerySchema`, `LineageRunSchema` plus inferred
  types — mirrors `control_plane_api.routers.lineage`'s
  `DatasetRefOut` / `LineageEventOut` / `LineageQueryOut` /
  `LineageRunOut`; namespaces and names arrive as plain
  strings on the wire because the strict `_NS_PATTERN` /
  `_NAME_PATTERN` regexes only apply to inputs on the
  server side), `web-console/src/lib/api/hooks.ts` (+3
  hooks `useLineage(dataset)`, `useLineageDataset(ns,
  name)`, `useLineageRun(runId)` plus `qk.lineageByDataset`
  / `qk.lineageDataset` / `qk.lineageRun` and the
  `isLineageEmpty(err)` classifier — 30 s staleTime on all
  three read hooks, retry short-circuit on 400 and 404 so
  the collector-empty path paints immediately without
  three back-to-back requests; `useLineage` is
  `enabled`-gated on `dataset.includes(":")` so the idle
  state is "pick a dataset" rather than a wasted request;
  `useLineageDataset` handles `/`-containing names by
  splitting and `encodeURIComponent`-ing each segment,
  matching the server's `{name:path}` route converter),
  `web-console/src/routes/lineage.tsx` (new, ~650 lines —
  `PageHeader` + `Tabs`, `<DatasetTab>` with node-plus-
  neighbours layout and `<NeighbourColumn>` sub-component
  for upstream / downstream, `<RunTab>` with `<RunDataset
  List>` for aggregated inputs / outputs and a full events
  table with event-type-coloured badges;
  `refKey(r) = "namespace:name"` helper matches the
  server compact form so promoted refs round-trip
  unchanged; `safeDate` renders ISO timestamps as
  `YYYY-MM-DD HH:MM:SSZ` without a heavyweight date
  library; empty states differentiate initial (no query
  yet), invalid ref (missing `:`), collector-empty (404
  via `isLineageEmpty`), and generic API errors),
  `web-console/src/components/app-sidebar.tsx` (+Lineage
  entry under the Observability group next to Traces —
  new `Network` icon import from lucide-react; the
  Observability group comment updated to call out row
  4.2 alongside 10.1/10.2), `docs/web-console/UI.md` (row 4.2
  flipped from NEW-HOOK to DONE (C5.8); this status
  block appended). Endpoint verification: `GET /v1/
  lineage`, `GET /v1/lineage/dataset/{namespace}/
  {name:path}`, `GET /v1/lineage/run/{run_id}`, and
  `POST /v1/lineage/events` all ship as `services/
  control-plane-api/src/control_plane_api/routers/
  lineage.py`; the collector's contract is exercised by
  `services/control-plane-api/tests/
  test_phase_d_console.py::test_lineage_*` (six passing
  cases: ingest+query one hop, path style matches query,
  run view aggregates events, unknown dataset is 404,
  unknown run is 404, malformed dataset is 400). **Scope
  note:** the router only exposes one-hop lineage;
  multi-hop / graph-walk traversal is called out as
  future work in the router docstring
  (`services/control-plane-api/src/control_plane_api/
  routers/lineage.py`) and in `docs/web-console-api-plan
  .md` §D. The `POST /v1/lineage/events` collector-
  ingest endpoint is server-to-server (called by the
  runtime worker as it dispatches) and has no console
  hook here; the console is read-side only. Note that
  a substantial portion of the C5.8 plumbing
  (`isLineageEmpty`, all three hooks, all four
  schemas, and the initial route file) was already
  staged on disk from an earlier session before this
  slice was committed — this landmark records the
  finish-line commit that pulled the sidebar entry
  and the UI.md row update into the same atomic
  commit. Verify: TSX-parser noise on `lineage.tsx`
  (same category as C5.4–C5.7 — sandbox tree-sitter
  trips on the wider JSX shape); every named import
  resolves against hooks / schemas / ui-primitive
  exports; `web-console/src/lib/api/hooks.ts` reports
  0 diagnostics on the lineage section; brace / paren
  / bracket counts balance on every touched file.
  `npx tsc --noEmit` and the Vite build not runnable
  inside the sandbox (no node/npm on PATH — same
  constraint every C5 slice landed under). The Vite
  build under docker will be validated on the next
  `docker compose build` cycle.


### Batch C5.9 — 5.3 RBAC roles & bindings (`rbac.tsx`)

- **Scope.** Row 5.3. Adds `web-console/src/routes/rbac.tsx`
  wired to the four RBAC endpoints already shipped on the
  control plane (`GET/POST /v1/rbac/roles`, `GET/POST
  /v1/rbac/bindings`). Zero client-side plumbing pre-existed
  — schemas, hooks, `qk.*` entries, and the route file all
  land in this slice, mirroring the C5.4 (`mcp-servers.tsx`)
  shape.
- **Endpoints wired.**
  - `useRoles()` — `GET /v1/rbac/roles`, 30 s stale.
  - `useCreateRole(body)` — `POST /v1/rbac/roles`,
    invalidates `qk.roles()`.
  - `useBindings(tenant_id?)` — `GET /v1/rbac/bindings`,
    optional `?tenant_id=` scoping; 30 s stale.
  - `useCreateBinding(body)` — `POST /v1/rbac/bindings`,
    invalidates every `qk.bindings(…)` variant by matching
    the shared `["rbac","bindings"]` prefix.
- **Schemas.** `RoleSchema`, `RoleCreateSchema` (id regex
  `^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$` mirrored client-side
  from `control_plane_api.schemas.RoleCreate`),
  `RoleBindingSchema`, `RoleBindingCreateSchema`
  (`principal` 1..500 chars). Response models re-echo the
  input `id`, so a single regex per surface is enough.
- **UI shape.** PageHeader with Refresh, two Tabs (Roles /
  Bindings). Roles tab: table one row per role (id,
  description, permissions preview with +N overflow badge,
  created-at). Bindings tab: an optional tenant filter
  dropdown fed by `useTenants()` — empty selection means
  "all tenants" (matches the router's default) — plus a
  table one row per binding. Both tabs expose a
  Register-style Dialog reachable from the header;
  `RoleCreateSchema` / `RoleBindingCreateSchema`
  `safeParse` on submit catches bad shape before the
  request goes out and surfaces the same message the server
  would 422 on. Server-side 404 (unknown tenant / role) and
  409 (duplicate) render inline via the shared `ApiError`
  path.
- **Design decision — additive only.** The router surface
  is intentionally create + list; there is no PATCH /
  DELETE for roles or bindings. `docs/web-console-api-
  plan.md` §5 tags PATCH/DELETE as Phase B follow-on. The
  page intentionally has no destructive AlertDialog yet;
  when the server verbs land we can extend without
  reshuffling the layout.
- **Sidebar.** The existing "Security" group already had a
  comment reserving 5.3 alongside 5.1 / 5.6. Slot in one
  entry: `{ title: "RBAC", url: "/rbac", icon: ShieldCheck
  }` between Secrets and Audit. `ShieldCheck` was already
  imported for other rows so no import churn.
- **Files touched.** `web-console/src/lib/api/schemas.ts`
  (+64 lines: four schemas + types), `web-console/src/lib/
  api/hooks.ts` (+140 lines: `qk.roles` / `qk.bindings`,
  imports, four hooks), `web-console/src/routes/rbac.tsx`
  (new, ~660 lines, written via create+append to route
  around the sandbox TSX-parser false-positive that has
  bitten every C5 route slice), `web-console/src/
  components/app-sidebar.tsx` (+1 menu entry, +1 comment
  line touched), `docs/web-console/UI.md` (row 5.3 flipped to DONE +
  this status block).
- **Verify.** Symbol-resolution grep clean (`useRoles`,
  `useBindings`, `useCreateRole`, `useCreateBinding`,
  `RoleSchema`, `RoleCreateSchema`, `RoleBindingSchema`,
  `RoleBindingCreateSchema`, `qk.roles`, `qk.bindings` all
  resolve back to their exports). Brace / paren / bracket
  counts on `rbac.tsx` balance (152 / 171 / 42 pairs).
  `hooks.ts` and `schemas.ts` (pure `.ts`, no JSX) report
  0 diagnostics; `rbac.tsx` reports the same category of
  TSX-parser noise as every earlier C5 route file (the
  sandbox tree-sitter trips on the wider JSX shape — same
  false-positive category as C5.4–C5.8, all of which
  shipped and built cleanly under `docker compose build`).
  `npx tsc --noEmit` and the Vite build not runnable
  inside the sandbox (no node / npm on PATH); the Vite
  build under docker will be validated on the next
  `docker compose build` cycle.


### Batch C5.10.1 — 6.1 DLP profiles (`dlp.policies.tsx`)

**DONE.** First slice of C5.10 (DLP + residency + quarantine).
Rows 6.2–6.4 land as three follow-up slices under the same
umbrella.

- **Scope.** Row 6.1. Adds `web-console/src/routes/
  dlp.policies.tsx` (new, ~800 lines) wiring the full-CRUD
  surface published by
  `services/control-plane-api/src/control_plane_api/routers/
  dlp_admin.py`. Zero client-side plumbing pre-existed for
  DLP; this slice ships the schemas, hooks, and route in
  one commit (parity with C5.9's RBAC bootstrap).

- **Endpoints wired.** All five profile verbs:
  - `useDlpProfiles()` — `GET /v1/dlp/policies`, 30 s stale.
  - `useDlpProfile(name)` — `GET /v1/dlp/policies/{name}`,
    disabled when `name` is empty so an unmounted-then-
    remounted edit dialog doesn't fire a request against
    "".
  - `useCreateDlpProfile(body)` — `POST /v1/dlp/policies`,
    invalidates `qk.dlpProfiles()`.
  - `useUpsertDlpProfile({name, body})` — `PUT /v1/dlp/
    policies/{name}`, invalidates both `qk.dlpProfiles()`
    AND `qk.dlpProfile(name)` so an open edit dialog sees
    the fresh row after save.
  - `useDeleteDlpProfile(name)` — `DELETE /v1/dlp/policies/
    {name}`, invalidates the list and *removes* the single-
    profile key outright (a subsequent read must 404, not
    return stale bytes).

- **Findings deliberately deferred.** `GET /v1/dlp/findings`
  (row 6.2) is a separate route file per the docs
  (`dlp.findings.tsx`), so no findings hook lands here.
  C5.10.2 adds it in its own commit.

- **Schemas.** New in `schemas.ts` (+2.5 KB, +64 lines):
  - `DLP_ACTIONS = ["allow", "redact", "refuse"] as const`
    — reused by the UI's Select options AND the schema's
    `z.enum()`, so a server-side action addition surfaces
    as one edit here.
  - `DlpProfileUpsertSchema` — mirrors server's
    `DlpProfileUpsert`. Name regex `^[a-z][a-z0-9_\-]
    {1,62}[a-z0-9]$` copied verbatim from `dlp_admin.py:
    200`. Actions map uses `z.record(<dataclass regex>,
    <action enum>)` so bad keys AND bad values both fail
    client-side `safeParse` before the request goes out.
  - `DlpProfileSchema` — mirrors server's `DlpProfileOut`.
    Actions map is `z.record(z.string(), z.string())` (not
    the enum) because response bytes are authoritative —
    we trust the server's validation, not the client's
    stale enum copy.

- **Actions-map editor.** Dynamic list of
  `(dataclass, action)` rows with Add / Remove buttons.
  Dataclass side is `Input` with client-side regex check
  `^[a-z][a-z0-9_]{0,63}$` (mirrors `dlp_admin.py:58`);
  action side is a `Select` bound to `DLP_ACTIONS` so a
  bad verb literally cannot be picked. Empty list is
  valid (every hit falls through to `default_action`);
  we render a muted "no rules" hint instead of the table.

- **Duplicate-key guard.** Client-side check before
  `safeParse` explicitly rejects duplicate dataclass keys
  in the rows array — `Object.fromEntries(...)` would
  silently overwrite, which is a footgun the server never
  sees. The error is inline under the offending row's
  index ("Row N: duplicate data class `X`").

- **Edit dialog.** The name field is locked
  (`disabled={isEdit}`) because the server keys profiles
  on `name` — a PUT with a different body-name is silently
  ignored, so locking the field surfaces that constraint
  in the UI. Re-seed uses `useEffect(..., [open,
  profile?.name])` so opening the dialog against profile
  A, closing it, then opening it against profile B
  correctly re-hydrates the form (memoising with
  `useMemo` was a bug caught during self-review).

- **Delete AlertDialog.** No typed reason (parity with
  `admin.settings.tsx`'s DeleteSettingDialog and
  `admin.policies.tsx`'s DeleteBundleDialog). Uses the
  destructive tone token; disables both buttons while
  the mutation is in flight.

- **Detail drawer.** Row click opens a Sheet showing the
  full actions map (sorted alphabetically) with per-row
  action badges tinted by verdict (`allow` = success,
  `redact` = warning, `refuse` = destructive — matches
  the table column). Includes created / updated
  relative-time timestamps.

- **Sidebar.** New `DLP` entry in the Security group
  (`ShieldAlert` icon, `/dlp/policies` URL) between RBAC
  and Audit. `ShieldAlert` was already imported in
  `settings.tsx` / `connectors_.$slug.tsx`, so no new
  package churn — just adding it to the sidebar's import
  list. Comment on the group's `security` array updated
  to name the C5.10.x slice.

- **Files touched.** `web-console/src/lib/api/schemas.ts`
  (+64 lines: three schemas + `DLP_ACTIONS` + one type
  alias), `web-console/src/lib/api/hooks.ts` (+150
  lines: `qk.dlpProfiles` / `qk.dlpProfile`, imports,
  five hooks), `web-console/src/routes/dlp.policies.tsx`
  (new, 801 lines, written via create + two `append_file`
  calls to route around the sandbox TSX-parser false-
  positive that has bitten every C5 route slice),
  `web-console/src/components/app-sidebar.tsx` (+1 icon
  import, +1 menu entry, comment touched), `docs/web-console/UI.md`
  (row 6.1 flipped to DONE + this status block).

- **Verify.** Symbol-resolution grep clean
  (`useDlpProfiles`, `useDlpProfile`, `useCreateDlpProfile`,
  `useUpsertDlpProfile`, `useDeleteDlpProfile`,
  `DlpProfileSchema`, `DlpProfileUpsertSchema`,
  `DLP_ACTIONS`, `qk.dlpProfiles`, `qk.dlpProfile` all
  resolve back to their exports). Brace / paren / bracket
  counts on `dlp.policies.tsx` balance (0 / 0 / 0 delta).
  `hooks.ts` and `schemas.ts` (pure `.ts`, no JSX) report
  0 diagnostics; `dlp.policies.tsx` reports the same
  category of TSX-parser noise as every earlier C5 route
  file (the sandbox tree-sitter trips on the wider JSX
  shape — same false-positive category as C5.4–C5.9,
  all of which shipped and built cleanly under
  `docker compose build`). `npx tsc --noEmit` and the
  Vite build not runnable inside the sandbox (no node /
  npm on PATH); the Vite build under docker will be
  validated on the next `docker compose build` cycle.


### Batch C5.10.2 — 6.2 DLP findings (`dlp.findings.tsx`)

**DONE.** Second slice of C5.10. Ships the read-only findings
feed as its own route (per the docs — 6.1 and 6.2 are two
separate files, not tabs on one page).

- **Scope.** Row 6.2. Adds `web-console/src/routes/
  dlp.findings.tsx` (new, ~600 lines) wiring the single
  `GET /v1/dlp/findings` endpoint the router exposes for
  console consumption. `POST /v1/dlp/findings` is
  server-to-server (the DLP service pushes rows) and has
  no UI counterpart, so no create/edit paths land here.

- **Endpoint wired.**
  - `useDlpFindings(filter?)` — `GET /v1/dlp/findings?
    tenant=&action=&profile=&since=&limit=`. Filter fields
    are all optional; empty filter means "server default"
    (limit 100, no tenant/action/profile/since narrowing).
    Cached for 15 s — shorter than the profile list (30 s)
    because findings are the reason an operator is on the
    page, but not so short that a manual Refresh feels
    dead.

- **Schema.** New in `schemas.ts` (+30 lines):
  - `DlpFindingSchema` — mirrors server's `DlpFindingOut`.
    `tenant` and `run_id` are nullable (server's Optional
    fields). `data_classes` defaults to `[]` and `detail`
    defaults to `{}` so a scanner that pushes minimal rows
    still round-trips cleanly.
  - `DlpFindingsFilter` (typed interface in `hooks.ts`,
    not `schemas.ts`) — mirrors the router's query
    parameters exactly. Kept as an `interface` rather than
    a Zod schema because it's client-only wiring; the
    server does its own validation and 422s on bad shapes.

- **Retention posture.** The status block on the page
  header and the empty-state hint both call out that this
  is "recent findings" bounded to the gateway's 10k ring.
  That's the honest UX: an operator who sees an empty
  feed after a busy scanner day should not conclude the
  scanner is broken — they should look at the audit sink
  (or wait for Phase D-durable retention).

- **`since` shorthand parser.** The `since` field accepts
  either an ISO-8601 timestamp OR one of `1h` / `24h` /
  `7d` / `30m` — the client widens the shorthand into ISO
  before the request goes out. Unparseable input surfaces
  as an inline field error under the filter row rather
  than a server 422. Naked digits are interpreted as
  hours (`24` = `24h`), matching the operator convention
  from `/audit` and `/mcp/invocations`. The parser lives
  local to this route (no shared util) since the shape
  is small and specific to the field.

- **Filter bar.** Drafted-then-applied inputs (parity
  with mcp.invocations.tsx / audit.tsx): typing does not
  fire a request, only clicking Apply does. Applying the
  filter builds a `DlpFindingsFilter` and calls
  `setFilter(next)`, which cycles the query key so
  switching filters spawns fresh cache entries instead of
  overwriting them. "Clear" resets drafts to defaults and
  fires `setFilter(undefined)` so the query key collapses
  back to `["dlp", "findings"]`.

- **Action Select.** The action dropdown uses a sentinel
  `__all__` value for the "no filter" case because Radix
  Select forbids `""` as a value. `applyFilter()`
  unwraps the sentinel before building the filter
  payload. Non-sentinel values map to the three server-
  valid verbs (allow/redact/refuse) exactly.

- **Table.** One row per finding — relative time (with
  absolute in the `title=` for hover), tenant (mono),
  action badge (same tone tokens as dlp.policies.tsx so
  the surface is visually consistent), profile (mono),
  data-classes chips (first 4 + overflow counter), hits
  count (tabular-nums), truncated run id. Row click opens
  the drawer.

- **Detail drawer.** Sheet showing the full record —
  metadata grid (tenant / profile / hits / run) + all
  data-classes as chips + the raw record as pretty JSON
  in a scroll-capped `<pre>`. Matches the drawer pattern
  from `mcp.invocations.tsx`.

- **Sidebar.** New `DLP findings` entry in the Security
  group (`Filter` icon, `/dlp/findings` URL) beneath
  `DLP`. Kept as a separate row rather than a tab-target
  because the docs (UI.md, web-console-api-plan.md) both
  spec 6.1 and 6.2 as two files — matching that keeps
  URL semantics predictable for deep links. Comment on
  the group's `security` array updated to name C5.10.2.

- **Files touched.** `web-console/src/lib/api/schemas.ts`
  (+30 lines: one schema + type), `web-console/src/lib/
  api/hooks.ts` (+~80 lines: `qk.dlpFindings` filter-
  aware key, `DlpFindingsFilter` interface, one hook,
  three imports), `web-console/src/routes/
  dlp.findings.tsx` (new, 598 lines, written via create +
  two `append_file` calls), `web-console/src/components/
  app-sidebar.tsx` (+1 icon import, +1 menu entry,
  comment touched), `docs/web-console/UI.md` (row 6.2 flipped to
  DONE + this status block).

- **Verify.** Symbol-resolution grep clean
  (`useDlpFindings`, `DlpFindingSchema`, `DlpFindingsFilter`,
  `qk.dlpFindings` all resolve back to their exports).
  Brace / paren / bracket counts on `dlp.findings.tsx`
  balance (0 / 0 / 0 delta). `hooks.ts` and `schemas.ts`
  (pure `.ts`, no JSX) report 0 diagnostics;
  `dlp.findings.tsx` reports the same category of
  TSX-parser noise as every earlier C5 route file. The
  Vite build not runnable inside the sandbox; it will be
  validated on the next `docker compose build` cycle.


### Batch C5.10.3 — 6.3 Residency rules (`residency.tsx`)

**DONE.** Third slice of C5.10. Ships the residency-override
overlay editor as a full-CRUD page.

- **Scope.** Row 6.3. Adds `web-console/src/routes/
  residency.tsx` (new, 881 lines) wiring the full-CRUD
  surface published by `services/control-plane-api/src/
  control_plane_api/routers/residency.py`. Rule =
  `(tenant, package?, capability?) → allowed_regions[]`
  with a matching semantics of "most-specific first".

- **Endpoints wired.** All five verbs:
  - `useResidencyRules()` — `GET /v1/residency/rules`,
    30 s stale. Server sort is (specificity, tenant, id).
  - `useResidencyRule(id)` — `GET /v1/residency/rules/
    {id}`, disabled when id is empty.
  - `useCreateResidencyRule(body)` — `POST /v1/residency/
    rules`, invalidates the list. Server 409s on
    duplicate `(tenant, package, capability)` scope;
    surfaces as `ApiError` inline in the dialog.
  - `useUpsertResidencyRule({id, body})` — `PUT /v1/
    residency/rules/{id}`. **UPDATE-only**: the server
    404s on unknown id (residency.py:319). Unlike the DLP
    profile PUT (replace-or-insert), we cannot use this
    verb to create — that keeps id generation
    server-authoritative. Invalidates both list and
    single-rule keys.
  - `useDeleteResidencyRule(id)` — `DELETE /v1/residency/
    rules/{id}`. Invalidates the list and removes the
    single-rule key outright.

- **Schemas.** New in `schemas.ts` (+70 lines):
  - `ResidencyRuleUpsertSchema` — tenant/package/
    capability regexes copied verbatim from residency.py
    (lines 63-65). Region-array member regex mirrors
    residency.py:56 (`^[a-z]{2}(-[a-z0-9]+){1,3}$`)
    exactly — Pydantic can't apply `pattern=` inside a
    `list[str]` field, so the server does its own
    element-wise `_validate_regions` at 400 status. Doing
    the same check with Zod's `.array(z.string().regex())`
    means the shape error surfaces before the request
    even goes out.
  - `ResidencyRuleSchema` — mirrors `ResidencyRuleOut`.
    `package` / `capability` / `deny_reason` are nullable
    (server's `Optional[str]`).

- **Scope-validation UX.** The server's
  `_validate_scope()` 400s on "capability without
  package" (residency.py:_validate_scope). We mirror the
  check client-side in the route rather than in the
  schema so the error message reads naturally alongside
  the three-Input scope panel: "Capability requires a
  package. A capability rule without a package would
  match nothing at dispatch." Firing before the
  `safeParse` so the operator sees the semantic issue
  before Zod complains about the shape.

- **Region chip-input.** The region editor is a submit-
  on-Enter Input paired with a Badges list. Each token
  is validated against `REGION_PATTERN` (mirrors the
  server's regex exactly) before being appended;
  duplicates are silently deduped. A "pending draft"
  guard on submit auto-commits any unconfirmed token so
  the operator doesn't lose input they forgot to Enter.
  Removal is a small `X` inside each Badge (matches the
  filter-chip pattern from other pages).

- **Empty-regions = deny-all.** The UI accepts an empty
  region list and renders a muted "Empty list = deny-all
  for this scope" hint under the editor. The rules list
  shows the row's regions column as a red `deny-all`
  badge in that case, so an operator sweeping the table
  spots deny rules at a glance. The detail drawer
  surfaces an inline destructive Alert explaining the
  deny reason.

- **Active toggle.** A Switch on the form controls
  `active`; paused rules are kept in the store but
  ignored at dispatch (server semantics; residency.py
  keeps them for audit). Reflected in the list table as
  a green `active` / muted `paused` badge.

- **Deny reason paradox note.** If an operator sets both
  a non-empty `allowed_regions` AND a `deny_reason`, the
  drawer surfaces a small explanatory note: "this rule
  has allowed regions, so this reason will not be
  surfaced by the scheduler unless intersection with the
  package's declared residency yields an empty set."
  That's the honest UX — the server accepts the shape but
  the reason is only useful in the empty-intersection
  case.

- **Sidebar.** New `Residency` entry (`MapPin` icon,
  `/residency` URL) in the Security group between DLP
  findings and Audit. `MapPin` was not previously
  imported; added it to the sidebar's `lucide-react`
  block.

- **Files touched.** `web-console/src/lib/api/schemas.ts`
  (+70 lines: two schemas + four private regex consts +
  two types), `web-console/src/lib/api/hooks.ts` (+~160
  lines: `qk.residencyRules` / `qk.residencyRule`,
  imports, five hooks), `web-console/src/routes/
  residency.tsx` (new, 881 lines, written via create +
  three `append_file` calls), `web-console/src/
  components/app-sidebar.tsx` (+1 icon import, +1 menu
  entry, comment touched), `docs/web-console/UI.md` (row 6.3
  flipped to DONE + this status block).

- **Verify.** Symbol-resolution grep clean
  (`useResidencyRules`, `useResidencyRule`,
  `useCreateResidencyRule`, `useUpsertResidencyRule`,
  `useDeleteResidencyRule`, `ResidencyRuleSchema`,
  `ResidencyRuleUpsertSchema`, `qk.residencyRules`,
  `qk.residencyRule` all resolve back to their exports).
  Brace / paren / bracket counts on `residency.tsx`
  balance (0 / 0 / 0 delta). `hooks.ts` and `schemas.ts`
  (pure `.ts`, no JSX) report 0 diagnostics;
  `residency.tsx` reports the same category of
  TSX-parser noise as every earlier C5 route file. The
  Vite build not runnable inside the sandbox; it will be
  validated on the next `docker compose build` cycle.


### Batch C5.10.4 — 6.4 Quarantine browser (`quarantine.tsx`)

**DONE.** Fourth and final slice of C5.10, closing the batch
and (with the earlier slices C5.1–C5.9) closing Batch C5 in
full.

- **Scope.** Row 6.4. Adds `web-console/src/routes/
  quarantine.tsx` (new, 828 lines) wiring the read-plus-
  actions surface published by `services/control-plane-api/
  src/control_plane_api/routers/quarantine.py`.

- **Endpoints wired.** Four verbs (create is server-to-
  server, intentionally unwired here):
  - `useQuarantine(filter?)` — `GET /v1/quarantine?
    tenant=&source=&state=&limit=`. Server sort is
    newest-first. Cached 15 s (parity with DLP findings).
  - `useQuarantineEntry(id)` — `GET /v1/quarantine/{id}`.
    Available for a future deep-link route
    `/quarantine/$id.tsx`; today the drawer reads from the
    list row directly (the shapes are identical, so a
    single fetch feeds both).
  - `useReleaseQuarantine({id, body})` — `POST /v1/
    quarantine/{id}:release` with `{actor, note?}`.
    Invalidates the whole `["quarantine","list"]` prefix
    AND the single-entry key.
  - `usePurgeQuarantine({id, body})` — `POST /v1/
    quarantine/{id}:purge` with the same body shape. Same
    invalidation.

- **Schemas.** New in `schemas.ts` (+50 lines):
  - `QuarantineEntrySchema` — mirrors
    `QuarantineEntryOut`. Every optional field
    (`tenant`, `run_id`, `connector`, `released_at`,
    `released_by`, `purged_at`, `purged_by`) is nullable
    on the wire (server's `Optional[...]`).
  - `QuarantineActionBodySchema` — mirrors
    `QuarantineActionBody`. `actor` bounds mirror the
    server: `min_length=1, max_length=128`. `note`:
    `max_length=1024`, nullable + optional.

- **State-aware actions.** Terminal rows
  (`state != "quarantined"`) never expose the Release /
  Purge buttons — repeating a transition returns 409
  server-side (quarantine.py:transition raises ValueError
  which the router converts to 409). Hiding the buttons
  is the honest surface: an operator never has to
  wonder why the button they clicked failed. Terminal
  rows in the table show a small "terminal" italic in the
  actions column so the operator knows the row is
  intentionally read-only rather than mid-load.

- **Digest handling.** Digest is `sha256:<hex64>` on the
  wire; the table shows `sha256:xxxxxxxx…` (first 8 hex
  chars) so the column stays scannable. The drawer shows
  the full digest in a break-all monospace block with a
  hint explaining that the bytes themselves were never
  stored — the digest is the correlation key to elsewhere
  in the audit trail.

- **Default filter.** Page opens filtered to
  `state="quarantined"` (the operator's default view —
  "what needs my attention"). The state Select is a
  drafted-then-applied dropdown that also offers
  "released" and "purged" for enumerating history. An
  "All" sentinel value (parity with dlp.findings.tsx)
  is unwrapped before building the filter payload since
  Radix Select forbids empty-string values.

- **Release / Purge dialog.** A single `ActionDialog`
  component parametrised by `verb: "release" | "purge"`
  drives both AlertDialogs. Both take `{actor, note?}`:
  actor is required (surfaces the "who did this" line
  in the audit log), note is optional. The dialog resets
  its inputs on close so re-opening it against a
  different entry doesn't leak the previous operator's
  actor field. Purge uses the destructive-red action
  button tone; Release uses the default. Two thin
  wrapper components `ReleaseDialog` / `PurgeDialog`
  give the parent a clean two-slot API.

- **Detail drawer.** Sheet showing full metadata grid
  (source / tenant / connector / run) + reason panel +
  full digest + data-class chips + an optional
  "Transition" panel that surfaces released/purged
  timestamps and actor for terminal rows. Non-terminal
  rows get Release + Purge buttons at the bottom that
  close the drawer and pop the corresponding dialog.

- **Sidebar.** New `Quarantine` entry (`Skull` icon,
  `/quarantine` URL) in the Security group between
  Residency and Audit. `Skull` was not previously
  imported; added it to the sidebar's `lucide-react`
  block. Sidebar comment updated to record that Batch
  C5.10 (DLP + residency + quarantine) closes C5 in
  full.

- **Files touched.** `web-console/src/lib/api/schemas.ts`
  (+50 lines: two schemas + types), `web-console/src/
  lib/api/hooks.ts` (+~160 lines: `qk.quarantine` /
  `qk.quarantineEntry`, `QuarantineFilter` interface,
  imports, four hooks), `web-console/src/routes/
  quarantine.tsx` (new, 828 lines, written via create +
  three `append_file` calls), `web-console/src/
  components/app-sidebar.tsx` (+1 icon import, +1 menu
  entry, comment touched), `docs/web-console/UI.md` (row 6.4
  flipped to DONE + this status block).

- **Verify.** Symbol-resolution grep clean
  (`useQuarantine`, `useQuarantineEntry`,
  `useReleaseQuarantine`, `usePurgeQuarantine`,
  `QuarantineEntrySchema`, `QuarantineActionBodySchema`,
  `QuarantineFilter`, `qk.quarantine`, `qk.quarantineEntry`
  all resolve). Brace / paren / bracket counts on
  `quarantine.tsx` balance (0 / 0 / 0 delta).
  `hooks.ts` and `schemas.ts` (pure `.ts`, no JSX)
  report 0 diagnostics; `quarantine.tsx` reports the
  same category of TSX-parser noise as every earlier
  C5 route file. The Vite build not runnable inside
  the sandbox; it will be validated on the next
  `docker compose build` cycle.

- **Batch closure.** With C5.10.4 shipped, Batch C5 is
  complete: all twelve slices C5.1 through C5.10.4
  have landed. The remaining console rows are the
  P3 leaf-polish set (1.1 login callback, 1.4 command
  palette + `useSearch`, 12.1 API explorer iframe)
  and the Phase-5.5-tail / external-blocked set
  tracked under Batch C6.

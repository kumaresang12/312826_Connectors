# Memory → Postgres persistence + real-connector integration plan

**Status:** proposed
**Owner:** platform
**Prereqs:** batches C1–C7 landed (web-console wired end-to-end to the gateway).
**Companion docs:**
`docs/planning/phased_implementation.md` (esp. Phase 15 SQL graduation store),
`docs/web-console/web-console-api-plan.md` §11 (frontend wiring),
`docs/planning/phase-5.6-plan.md` (connector instance lifecycle),
`services/control-plane-api/README.md` (repository backends),
`deploy/local/README.md` (compose harness).

**Successor plan:** `docs/planning/connector_integration_plan.md` — the P1–P6
pattern register and per-connector integration matrix for the full
~40-connector rollout. That work starts **only after this plan
(Parts A–D) is fully landed**: durable state is a hard prerequisite
for real-connector onboarding, since checkpoints, DLQ retention,
approvals, and connection registration all need to survive restart
before we can honestly claim a connector is "integrated."

---

## 0. Why this document exists

Two questions to answer, in order:

1. **Is state actually durable?** The web console now shows real rows
   for tenants, packages, connector instances, runs, approvals,
   webhook subscriptions, DLQ items, schedules, MCP policies. Are
   those rows written to Postgres — surviving `docker compose down`
   — or do they evaporate on restart?
2. **Can we drive a real connector end-to-end from the console?**
   Pick a shipped connector (`postgres-cdc`, `salesforce-orders`),
   register its package, create a connection through the wizard,
   validate → discover → plan → execute, and see the run + checkpoint
   land in the console.

Both must be true before we can call the platform "beta usable". Part
A audits the current state; Parts B–D lay out concrete, commit-sized
milestones to fix it.

---

## Part A — Persistence audit (grounded in code, {{today}})

### A.1 What the code says

Grep the repo for `InMemory*` vs `SQLAlchemy*` and the reality is:

| Surface | Default backend | SQL backend exists? | Toggle |
|---|---|---|---|
| `control-plane-api` core (`tenants`, `packages`, `package_versions`, `connector_instances`, `runs`, `checkpoints`, `pats`, `feature_flags`, `role_bindings`, `roles`, `audit_log`, `secret_refs`) | `InMemoryRepository` | **Yes** — `SQLAlchemyRepository` in `services/control-plane-api/src/control_plane_api/db/repository.py`, 3 Alembic migrations under `alembic/versions/` | `CF_CONTROL_DATABASE_URL` |
| Graduation store (Phase 14/15) | `InMemoryGraduationStore` | **Yes** — `SQLAlchemyGraduationStore` in `db/graduation.py` | same env var |
| Ring roster (Phase 15) | `InMemoryRingRoster` | **Yes** — `SQLAlchemyRingRoster` in `db/graduation.py` | same env var |
| Wheel artifact store | `LocalArtifactStore` (filesystem) | n/a — files, not rows | disk path |
| `northbound-rest` connection registry | `InMemoryConnectionResolver` seeded from `CF_NR_CONNECTIONS_FILE` (JSON) | **No** | file-only |
| `northbound-webhooks` subscriptions | `InMemorySubscriptionStore` | **No** | none |
| `northbound-webhooks` delivery attempts / DLQ ring | `InMemorySubscriptionStore` internal state | **No** | none |
| `dlq-replay` DLQ store | `InMemoryDlqStore` (capacity-bounded LRU) | **No** | none |
| `approvals` request/decision store | `InMemoryApprovalStore` | **No** | none |
| `scheduler` schedule table | in-memory dict; Kafka bus is durable, the *table* is not | **No** | none |
| `policy-plane` bundle store | `InMemoryBundleStore` | **No** (bundles are typically rehydrated from OCI on boot) | OCI ref |
| `northbound-mcp` policy bindings | proxied to control-plane repository | inherits from A.1 row 1 | same env var |

### A.2 The two-line finding

```yaml
# deploy/local/docker-compose.yaml:205
control-plane-api:
  environment:
    CF_CONTROL_DATABASE_URL: ""     # <-- deliberately empty
```

Postgres is up and healthy right next to it (see the `postgres`
service block at the top of the same file, with logical-replication
already turned on for `postgres-cdc`). **Flipping this one string
to `postgresql+asyncpg://cf:cf@postgres:5432/cf` moves ~70 % of the
console's writable surface onto durable storage** — every row backed
by `control-plane-api` (packages, instances, checkpoints, PATs,
audit, RBAC, graduation, rings, MCP policies via the proxy).

The other 30 % (webhook subscriptions, DLQ items, approvals,
northbound-rest connections, scheduler entries) currently has **no
SQL backend at all** and needs one built.

### A.3 Test-suite constraint

The `InMemory*` implementations must stay — the unit-test suites for
`cf-approvals`, `northbound-webhooks`, `dlq-replay`, and the
control-plane routers all rely on the hermetic in-memory path (no
Postgres in CI). Every migration in Part B keeps the `InMemory*`
class as the default when the corresponding env var is unset, exactly
like the control-plane already does.

---

## Part B — Persistence remediation roadmap

Five milestones, each a **single atomic commit** (project convention).
Every step ships with a paired test module and — where a new table is
added — an additive Alembic migration; no destructive schema change
lands in one shot.

### B.M1 — Flip the switch on control-plane-api (compose only)

**Change surface (2 files):**

- `deploy/local/docker-compose.yaml` — set
  `CF_CONTROL_DATABASE_URL: "postgresql+asyncpg://cf:cf@postgres:5432/cf"`,
  add a one-shot `control-plane-migrate` init container that runs
  `alembic upgrade head` against the same URL before
  `control-plane-api` starts, and add `condition: service_completed_successfully`
  on that init container to the `control-plane-api` `depends_on` block.
- `deploy/local/README.md` — update the "State" paragraph to say
  Postgres is now the default in the local harness and document the
  escape hatch (unset the env var for ephemeral runs).

**Why an init container:** the SQL suite in
`services/control-plane-api/tests/test_sql_graduation_store.py`
already proves the migration is idempotent and safe on sqlite; the
same command works on Postgres. Doing it in an init container
(instead of at app startup) keeps the API pod stateless and matches
how we'll deploy in prod (a `Job` in k8s).

**Acceptance:**

1. `docker compose -f deploy/local/docker-compose.yaml up -d` boots
   cleanly.
2. `docker compose exec postgres psql -U cf -d cf -c '\dt'` lists all
   Phase-1 + Phase-15 tables.
3. Create a connector instance in the console, run
   `docker compose restart control-plane-api`, refresh — the row is
   still there.
4. `pytest services/control-plane-api` still green (in-memory default
   for tests).

**Commit message:** `feat(local): enable Postgres-backed control plane in dev harness (M1)`

---

### B.M2 — northbound-webhooks: SQL subscription store

**Why first (after M1):** subscriptions carry secrets (HMAC signing
keys) that today are lost on every restart. That makes the console's
"reveal-once secret" card (row 12.2, C7.4) technically dangerous —
users think they've saved a webhook and it silently vanishes.

**New files:**

- `services/northbound-webhooks/src/northbound_webhooks/db/models.py`
  — `subscriptions` table (id, tenant, connector, event_types,
  target_url, hmac_key_ciphertext, filter_expr, created_at,
  disabled_at) + `delivery_attempts` table for the SLO histogram the
  Grafana dashboard already reads.
- `services/northbound-webhooks/src/northbound_webhooks/db/store.py`
  — `SQLAlchemySubscriptionStore` mirroring the `InMemory*` protocol
  (`add`, `get`, `list`, `delete`, `matching`).
- `services/northbound-webhooks/alembic/` — new Alembic root with a
  single `0001_initial.py` migration.
- `services/northbound-webhooks/tests/test_sql_store.py` — same
  fixture pattern as `test_sql_graduation_store.py` (skipped when
  `[sql]` extra absent, sqlite for CI).

**Modified files:**

- `services/northbound-webhooks/src/northbound_webhooks/app.py` —
  add settings block (`CF_WH_DATABASE_URL`); pick SQL store when set,
  else `InMemorySubscriptionStore`. Do **not** change the store
  Protocol so `test_app.py` / `test_delivery_worker.py` still bind
  against `InMemorySubscriptionStore`.
- `services/northbound-webhooks/pyproject.toml` — new `[sql]` extra
  (sqlalchemy + aiosqlite + asyncpg + alembic), matching the shape of
  `services/control-plane-api/pyproject.toml`.
- `deploy/local/docker-compose.yaml` — add
  `CF_WH_DATABASE_URL: "postgresql+asyncpg://cf:cf@postgres:5432/cf"`
  and a `northbound-webhooks-migrate` init container.

**Acceptance:** create a webhook via the console, restart
`northbound-webhooks`, verify the row + its HMAC secret still work
(re-verify a signed delivery replay).

**Commit message:** `feat(webhooks): SQLAlchemy subscription store + Alembic (M2)`

---

### B.M3 — dlq-replay: SQL DLQ store

**Motivation:** the LRU eviction in `InMemoryDlqStore` is exactly
what an operator does not want on the DLQ — old poison payloads get
silently dropped once capacity is hit. Postgres backing removes the
capacity ceiling and gives us a proper audit trail for compliance
(GxP / PRC flows require dead-lettered records to be retained).

**Shape:** identical to M2.

- `services/dlq-replay/src/dlq_replay/db/{models,store}.py` — one
  `dlq_items` table (id, tenant, connector, run_id, first_seen_at,
  last_attempt_at, status, payload_ciphertext, error_kind,
  poison_hash) + `dlq_replay_attempts`.
- Alembic root, `SQLAlchemyDlqStore`, new `[sql]` extra, settings
  toggle `CF_DLQ_DATABASE_URL`, init container.
- Keep `InMemoryDlqStore` for tests; keep the capacity knob as a
  no-op parameter when the SQL backend is active (it's unbounded).

**Acceptance:** replay a poison record from the console (already
wired in C4 / C7), restart `dlq-replay`, verify the item shows
`replayed_at` set and stays in the list.

**Commit message:** `feat(dlq-replay): SQLAlchemy DLQ store + Alembic (M3)`

---

### B.M4 — approvals: SQL approval store

**Motivation:** the "1-of-N approver quorum" is meaningless if a pod
restart resets pending requests. This is also the store that P-16
(DLP block-then-approve) will call on every high-severity event once
Phase 5.5 ships, so we need it durable before Phase 5.5.

**Shape:** identical to M2/M3.

- New tables: `approval_requests`, `approval_decisions` (foreign key
  on `request_id`, so we get a full audit trail of who approved
  when).
- `SQLAlchemyApprovalStore` conforming to the existing
  `ApprovalStore` Protocol in `libs/cf-approvals/src/cf_approvals/store.py`.
- Settings toggle `CF_APPROVALS_DATABASE_URL`, init container.

**Acceptance:** create an approval request (row 5.4 in the console),
restart `approvals`, decision still resolvable; the audit trail
survives.

**Commit message:** `feat(approvals): SQLAlchemy approval store + Alembic (M4)`

---

### B.M5 — northbound-rest: SQL connection registry

**Motivation:** connections are what tie a connector instance
(control-plane row, already durable after M1) to an actual runtime
target. Today they come from a JSON file at boot; the console can
create instances but the runtime plane can't reach the new
connection until an operator re-generates the JSON and restarts.
This is the last "why did my new connection not work?" foot-gun.

**Shape:**

- `services/northbound-rest/src/northbound_rest/db/{models,store}.py`
  — one `connections` table (name, tenant, connector, connector_version,
  config_values_ciphertext, secret_refs_json, created_at).
- `SQLAlchemyConnectionResolver` matching the existing resolver
  protocol used by `services/northbound-rest/src/northbound_rest/composition.py:111`.
- **New router**: `POST/DELETE /v1/connections` on `northbound-rest`
  itself, so the control-plane's connector-instance router can call
  it as part of the `POST /v1/connectors` flow. (Wire the reverse
  proxy the same way `northbound_rest_url` is already used in
  `routers/connectors.py`.)
- Keep the JSON-file bootstrap path — it's still useful for seeding
  dev fixtures — but treat it as read-through into the SQL store on
  boot when the DB is empty.

**Acceptance:** through the console's Create Wizard (route
`connections_.new.tsx`), create a new connection, restart
`northbound-rest`, trigger a run — the run reaches the connector
without any file edit.

**Commit message:** `feat(northbound-rest): SQL connection registry + register-on-create (M5)`

---

### B.M6 (optional, deferred) — scheduler durable schedule table

Not blocking beta: schedules are cheap to reconstruct and the Kafka
bus itself is already durable. Track this as a follow-up in
`docs/planning/phased_implementation.md` under "post-Phase 5.5 hardening".

---

## Part C — Real connector integration

Two connectors ship in this repo today:

- `connectors/postgres-cdc` — logical-replication CDC over pgoutput,
  registers a `SupportsCDC` capability, resumes from LSN checkpoints.
- `connectors/salesforce-orders` — REST-pull with cassette replay,
  used by the Phase 5.5 e2e test.

Both are wired into the runtime worker via the
`connector_framework.plugins` entry-point group
(`services/runtime-worker/src/runtime_worker/loader.py:66`). They
appear in the console *only after* their package rows exist in the
control plane. Right now that seeding is done by the
`package-seeder` init container for `salesforce-orders` but is
manual for `postgres-cdc`.

### C.1 The end-to-end path we want to demo

```
[web console] ──1──> [control-plane-api]
                          │
                          │ 2 POST /v1/connectors  (persist instance)
                          │ 3 POST /v1/connectors/{id}:validate   ──┐
                          │ 4 POST /v1/connectors/{id}:discover  ──┼──> [northbound-rest] ──> loaded connector plugin
                          │ 5 POST /v1/connectors/{id}:plan      ──┘
                          │
                          │ 6 POST /v1/connectors/{id}:execute   ─────> [scheduler] ─Kafka─> [runtime-worker] ──> plugin.execute
                          │                                                                       │
                          │ 7 checkpoints written back                                            │
                          │<──────────────────────────────────────────────────────────────────────┘
                          │
                          │ 8 GET /v1/runs, /v1/runs/{id}/events (SSE)
[web console] <────────── │
```

Every arrow already exists in code. What's missing is a scripted
happy-path that a developer can run in one command to prove all
eight steps end to end.

### C.2 Milestone I1 — `postgres-cdc` happy-path fixture

**Deliverables (new files):**

- `deploy/local/fixtures/postgres-cdc/seed.sql` — creates a
  `demo` schema, one table `demo.orders(id serial pk, total numeric,
  updated_at timestamptz)`, a replication user, a publication
  `demo_pub` covering `demo.orders`, and a slot `demo_slot`. Runs as
  part of the `postgres` service's `docker-entrypoint-initdb.d/`.
- `deploy/local/fixtures/postgres-cdc/register.sh` — thin wrapper
  that calls `POST /v1/packages` (register the version currently on
  disk) and `POST /v1/tenants` for a demo tenant. Idempotent so it
  can run multiple times.
- `services/package-seeder/src/package_seeder/seeder.py` — extend
  to also seed the `postgres-cdc` package (same treatment as
  `salesforce-orders` today), gated on a `CF_SEED_POSTGRES_CDC=1`
  env var so the existing test golden doesn't drift.
- `docs/runbooks/demo-postgres-cdc.md` — 6-step operator playbook:
  bring stack up, run `register.sh`, open console, create instance
  via wizard, watch events flow when `psql -c "INSERT INTO
  demo.orders …"` is fired.

**Modified files:**

- `deploy/local/docker-compose.yaml` — add a `demo-generator`
  optional profile (`profiles: [demo]`) that runs a tiny sh loop
  inserting rows into `demo.orders` every 10s, so the console shows
  a heartbeat of change events on the run detail page.
- The `postgres` service picks up `seed.sql` automatically because
  it's in `docker-entrypoint-initdb.d`.

**Acceptance (all in the browser):**

1. Landing page shows the `postgres-cdc` package under
   Marketplace → Catalog.
2. Create-connection wizard succeeds; the "Discovered assets" pane
   shows `demo.orders` with its column list.
3. Trigger `stream_changes`; the run detail page's SSE stream
   surfaces at least one `ChangeEvent` per `demo.orders` insert.
4. Checkpoints page (row 3.5) shows an LSN advancing over time.
5. Kill `runtime-worker`, restart — the next run resumes from the
   last LSN (proven by the run event log not re-emitting past
   inserts).

**Prereq:** M1 must have landed (checkpoints are meaningless if
they live in RAM on `control-plane-api`).

**Commit message:** `feat(demo): postgres-cdc end-to-end fixture + register script (I1)`

---

### C.3 Milestone I2 — `salesforce-orders` cassette happy-path

The Salesforce connector already has a cassette-replay mode that the
Phase 5.5 e2e test uses (`tests/e2e/test_phase55_salesforce_dlq_replay.py`).
We reuse it here so the demo doesn't need real Salesforce creds.

**Deliverables:**

- `deploy/local/fixtures/salesforce-orders/cassette.json` — copy of
  the existing test cassette, checked into the harness.
- `deploy/local/fixtures/salesforce-orders/register.sh` —
  parallel of C.2's `register.sh`.
- Extend the `runtime-worker` container to mount the cassette dir
  and set `CF_CONNECTOR_SALESFORCE_ORDERS_CASSETTE=/fixtures/…`.
- `docs/runbooks/demo-salesforce-orders.md`.

**Acceptance:**

1. Console wizard renders the connector's `config_schema` fields
   (`instance_url`, `client_id`, `client_secret`) — cassette mode
   accepts any values.
2. Discover returns the `Order` sObject.
3. Execute streams a bounded set of orders from the cassette; the
   DLQ list stays empty; the poison-record cassette entry lands in
   DLQ and is visible on row 7.1.
4. Approvals row 5.4 fires for the poison record (the connector
   raises a `TerminalError` above the DLP severity threshold — see
   `POISON_PK_VALUE` in `connectors/salesforce-orders/src/…/connector.py`).

**Commit message:** `feat(demo): salesforce-orders cassette fixture + register script (I2)`

---

### C.4 Milestone I3 — "New connector" onboarding rehearsal

Take a third connector — one not shipped in-tree — and register it
purely through the console + `cf` CLI. Two motivations:

- Proves the SDK boundary (`cf-sdk`) is clean; someone outside the
  monorepo can ship a wheel.
- Exercises the wheel-gate + graduation pipeline (Phase 14/15)
  against a fresh package name, catching drift.

**Deliverables:**

- `docs/runbooks/onboard-third-party-connector.md` — walkthrough
  starting from `cf new rest-pull my-crm`, then `cf test`, then
  `cf publish` producing a wheel, then `POST /v1/packages` from the
  console's package upload dialog.
- No code changes (this is a doc + rehearsal milestone).

**Acceptance:** a new engineer follows the runbook cold and reaches
"my first change event" in under 30 minutes.

**Commit message:** `docs(runbooks): third-party connector onboarding walkthrough (I3)`

---

## Part D — Sequencing, exit criteria, tests

### D.1 Recommended commit order

The persistence work (Part B) must precede the connector work
(Part C) because I1/I2 assert on checkpoint durability and DLQ
retention — both of which only work after M1 and M3 respectively.

| # | Commit | Blocks |
|---|---|---|
| 1 | B.M1 flip `CF_CONTROL_DATABASE_URL` in compose | I1 (checkpoints), I2 (audit) |
| 2 | B.M2 SQL webhook subscriptions | (unblocks webhook demos, no I dep) |
| 3 | B.M3 SQL DLQ store | I2 acceptance step 3 (DLQ visibility) |
| 4 | B.M4 SQL approvals | I2 acceptance step 4 (approval fires) |
| 5 | B.M5 SQL nb-rest connections | I1/I2 (create instance ⇒ run works without file edit) |
| 6 | C.I1 postgres-cdc fixture | — |
| 7 | C.I2 salesforce-orders fixture | — |
| 8 | C.I3 third-party onboarding runbook | — |

Eight commits, each ≲300 lines, each independently revertable —
matches the project's one-slice-per-commit convention.

### D.2 Test additions per milestone

Every milestone lands with tests in the shape already established by
`services/control-plane-api/tests/test_sql_graduation_store.py`
(the reference for how we test SQL vs in-memory parity):

- `pytestmark = pytest.mark.skipif(...)` on the `[sql]` extra so CI
  without asyncpg / aiosqlite still passes.
- One test class per store method, asserting parity with the
  matching in-memory test.
- One "restart survives" test that closes + reopens the sessionmaker
  and re-reads a row.
- For M5 + I1/I2, one integration test under `tests/e2e/` that
  drives the full HTTP path with `httpx.AsyncClient(app=…)`.

### D.3 Exit criteria for "beta usable"

The batch is done when **all** of these are true:

1. `docker compose down -v` then `up -d` still shows the console's
   previously-created rows (packages, instances, webhook subs, DLQ
   items, approvals, connections). No cold-start data loss anywhere.
2. `pytest -q` green across the workspace, including the `[sql]`
   extras (`uv sync --all-extras && pytest -q`).
3. The postgres-cdc demo runbook completes cleanly on a fresh
   checkout in under 10 minutes.
4. The salesforce-orders demo runbook exercises the DLQ → replay
   loop, and both approval + audit rows survive
   `docker compose restart approvals control-plane-api`.
5. `docs/planning/phased_implementation.md` gets a new "Phase 5.4 —
   Durable state + real-connector rehearsal" section referencing
   this document (matches the pattern used when Phase 5.5 was
   inserted).
6. `docs/web-console/UI.md` row-status table: no row still says "in-memory only"
   in its notes column.

### D.4 Explicit non-goals

- **Multi-region / HA Postgres.** Local harness stays single-node.
  Prod HA is a Phase 6 (residency & DR) concern.
- **Encryption-at-rest for secrets in `subscriptions` /
  `connections`.** The columns are named `*_ciphertext` on purpose
  but the actual envelope encryption via the auth broker is a Phase
  10 follow-up. For M2/M5 the columns store plaintext and are
  flagged `TODO(phase-10-envelope-encrypt)` in the migration.
- **Scheduler durability (M6).** Deferred; not blocking beta.
- **DLP / residency enforcement on demo data.** Fixtures use
  `data_class=internal` so P-16 stays quiet during demos.

### D.5 Risks & mitigations

| Risk | Mitigation |
|---|---|
| Alembic migration on a running Postgres deadlocks under load. | Use init containers (not app-startup migrations); each migration is additive (`CREATE TABLE`, `CREATE INDEX CONCURRENTLY`-equivalent), never `ALTER`. |
| Per-service `[sql]` extras balloon the container images. | Reuse the shared `services.Dockerfile` recipe; sqlalchemy/asyncpg/alembic wheels are ~15 MB combined. |
| Test suite becomes Postgres-dependent. | Every `SQLAlchemy*` store test uses `sqlite+aiosqlite` (already proven for the graduation store); Postgres is only used in the e2e docker-compose tests. |
| The console's optimistic UI stops matching Postgres because of read-after-write lag. | All writes go through the control-plane's own repository (single writer); the console's TanStack Query invalidation keys already re-fetch on mutation success. |
| Encrypted secret columns block a rollback. | Ship each migration as pure additive DDL; the rollback path is `DROP TABLE`. No column type change on existing tables. |

### D.6 Follow-ups (out of scope, tracked here)

- **Envelope encryption** of secret columns via the Phase-10 auth
  broker (unblocks GxP/PHI connectors).
- **Backup + PITR** for the compose Postgres — currently the volume
  is unnamed, so `docker compose down -v` wipes it. Fixed by naming
  the volume in M1's compose diff.
- **Scheduler durability** (M6) — track under Phase 5.5 or
  post-Phase-5.5 hardening.
- **Cross-service transactional consistency** between control-plane
  `connector_instances` writes and northbound-rest `connections`
  writes: today the M5 endpoint is called from `POST /v1/connectors`
  best-effort. If the second call fails we log + surface a warning
  banner; a proper outbox pattern is a Phase 6 concern.

---

**End of plan.** Ready to open commits in the order in D.1 whenever
you say go.

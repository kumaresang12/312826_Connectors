# Demo: postgres-cdc end-to-end (Part C / I1)

**Goal:** prove the reference `postgres-cdc` connector streaming *real*
row-level changes off a *real* Postgres, end to end through the runtime
plane — and resuming after a worker restart.

This is a **real** integration: a dedicated `demo-postgres`
(`debezium/postgres:16` + the `postgresql-16-wal2json` plugin, built from
`deploy/local/fixtures/postgres-cdc/Dockerfile`) with a logical
replication slot. The connector consumes the slot with
`pg_logical_slot_get_changes` — which decodes the next batch **and**
advances `confirmed_flush_lsn` to the next transaction boundary in one
call — so the **slot itself is the durable cursor**. Resume-after-restart
works even though the worker's checkpoint handle is in-memory: the
runtime checkpoint (last emitted record's LSN) is only a hint; on the
next run `start()` tries to fast-forward the slot to it and tolerates the
`ObjectNotInPrerequisiteState` Postgres raises when the slot is already
ahead (the common case, since `get_changes` consumed to a boundary).

---

## What the harness gives you

| Piece | Where |
|---|---|
| Demo DB + wal2json slot | `demo-postgres` service; seeded by `deploy/local/fixtures/postgres-cdc/seed.sql` |
| Package in the catalogue | `package-seeder` with `CF_SEED_POSTGRES_CDC=1` (on by default in compose) |
| Tenant + Vault secret + config | `deploy/local/fixtures/postgres-cdc/register.sh` |
| Change heartbeat (optional) | `demo-generator` service under the `demo` compose profile |
| Real replication client | `connectors/postgres-cdc` `_PsycopgReplicationClient` (wal2json) |

The connection config the demo uses:

```json
{
  "host": "demo-postgres",
  "port": 5432,
  "database": "demo",
  "user": "cf_repl",
  "slot_name": "demo_slot",
  "publication": "demo_pub",
  "streams": ["demo.orders"],
  "password": "vault://secret/data/tenants/dev/connectors/postgres-cdc/demo-orders#password"
}
```

The `password` is a `vault://` reference — the control plane routes it
into the connection's `secret_refs` on create, and the worker resolves
it against the dev Vault (seeded by `register.sh`).

---

## The 6 steps

### 1. Bring the stack up

```bash
cd deploy/local
docker compose up -d --build
```

Wait for `demo-postgres` to become healthy (`seed.sql` runs on first
init, creating the `demo.orders` table + `demo_pub` + `demo_slot`) and
for `package-seeder` to exit 0.

### 2. Register the demo (tenant + package + Vault secret)

```bash
./fixtures/postgres-cdc/register.sh
```

Idempotent. It ensures the `dev` tenant, confirms the `postgres-cdc`
package is `PUBLISHED`, and writes the DB password into Vault at
`secret/tenants/dev/connectors/postgres-cdc/demo-orders`. It prints the
connection config to paste in the next step.

### 3. Create the connection

Open the console at <http://localhost:8091> → **Connectors** → the
`postgres-cdc` card → **Create connection**. In the wizard's **Configure**
step, paste the JSON printed by `register.sh` (name it `demo-orders`).
Save.

> Prefer the API? Re-run with `CREATE_INSTANCE=1 ./fixtures/postgres-cdc/register.sh`
> to `POST /v1/connectors` for you.

### 4. Trigger a run

Use the console's **Trigger run** button on the connection detail page, or
the control-plane `:execute` endpoint (it forwards to northbound-rest with
the `Idempotency-Key` header for you). `:execute` takes the instance
**id** (UUID), not the name:

```bash
IID=$(curl -s 'http://localhost:8080/v1/connectors?package_name=postgres-cdc' \
  -H 'x-cf-principal: spiffe://local/demo' | python3 -c 'import sys,json;print(json.load(sys.stdin)[0]["id"])')

curl -s -X POST "http://localhost:8080/v1/connectors/${IID}:execute" \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: spiffe://local/demo' \
  -d '{"capability":"stream_changes","input":{"max_events":100}}'
```

Prefer to skip the control plane? Dispatch straight at `northbound-rest`
(the `Idempotency-Key` goes in the **header**, body is just `{"input":…}`):

```bash
curl -s -X POST \
  -H 'content-type: application/json' \
  -H 'x-tenant-id: dev' \
  -H 'x-cf-principal: spiffe://local/demo' \
  -H 'Idempotency-Key: demo-run-1' \
  http://localhost:8081/v1/connections/demo-orders/actions/stream_changes \
  -d '{"input":{"max_events":100}}'
```

### 5. Generate changes and watch them flow

Fire some inserts (or start the heartbeat generator):

```bash
# one-off
docker compose exec demo-postgres \
  psql -U cf -d demo -c \
  "INSERT INTO demo.orders (total) VALUES (12.34),(56.78);"

# or a steady 10s heartbeat
docker compose --profile demo up -d demo-generator
```

Trigger `stream_changes` again; the run's emitted **records** are one
`ChangeEvent` per row (`op`, `primary_key`, `before`/`after`,
`source_position` = LSN). The worker publishes them to the Kafka results
topic, which is the ground truth for the demo:

```bash
docker compose exec kafka kafka-console-consumer \
  --bootstrap-server localhost:9092 \
  --topic cf.results.postgres-cdc --from-beginning --timeout-ms 6000
```

Example (two runs, resume with no re-emission):

```
run-…ce93  ok  records=1  [insert id=7]
run-…b067  ok  records=1  [insert id=8]   # only the NEW row
```

> **Note — run status shows `pending`.** In the local stack nothing
> consumes `cf.results.*` back into `northbound-rest`'s in-memory run
> registry, so `GET /v1/runs/{id}` (and the console **Records** panel)
> keep showing `pending` / empty even though the work completed. Read the
> results topic (above) to see the emitted `ChangeEvent`s. Closing this
> results→registry loop is tracked in *Known gaps*.

### 6. Prove resume after a worker restart

```bash
# insert a few rows, run once (consumes + advances the slot),
# then insert MORE rows and restart the worker:
docker compose restart runtime-worker
```

Trigger `stream_changes` again: the run emits **only the rows inserted
since the last confirmed LSN** — the slot resumed from
`confirmed_flush_lsn`, not from the beginning. That is the durability
guarantee, proven without any external checkpoint store.

---

## Teardown

```bash
docker compose --profile demo down          # keep data
docker compose --profile demo down -v        # also wipe demo_pgdata (re-runs seed.sql next boot)
```

---

## Known gaps (tracked, out of scope for I1)

These console acceptance items from the plan need cross-plane work that
is **not** part of this milestone; the demo above does not depend on
them:

- **Wizard "Discovered assets" pane / validate step.** `northbound-rest`
  has no `validate`/`discover` endpoint that reaches a loaded plugin, so
  the wizard's discover step is a no-op today. Create the connection
  from the config JSON directly.
- **Checkpoints page (LSN advancing).** The worker uses an in-memory
  checkpoint handle (`Executor()` default); wiring the SQL
  `SQLCheckpointHandle` per-run + a control-plane read path is its own
  milestone. Resume is instead proven via the replication slot (step 6).
- **Run status never leaves `pending`.** No consumer reads
  `cf.results.postgres-cdc` back into the run store, so the API/console
  status is not updated after the worker finishes. Also note the run-id
  mismatch: control-plane's `RunRecord.id` differs from the runtime
  `run_id` the worker keys results by, so any bridge must first correlate
  the two (e.g. persist the upstream run id on the record). The emitted
  records are visible on the Kafka results topic (step 5).

## Harness wiring notes

- `northbound-rest` co-locates an **in-process** scheduler
  (`build_scheduler`) that reads `CF_SCHEDULER_*` from its own container.
  Compose now sets `CF_SCHEDULER_BUS_BACKEND=kafka` +
  `CF_SCHEDULER_KAFKA_BOOTSTRAP_SERVERS=kafka:9092` there so dispatched
  runs are published to `cf.runs.{connector}` and reach the standalone
  `runtime-worker`. Without it the scheduler falls back to an in-memory
  bus and runs sit `pending` forever, never reaching the worker.
- The `runtime-worker` image bakes the connector source, so changes to
  `connectors/postgres-cdc` require
  `docker compose build runtime-worker && docker compose up -d runtime-worker`.

# Local developer harness

A single-command Docker Compose bundle that runs every Python service
in this workspace plus the backing infrastructure they need, so you
can develop and smoke-test connectors end-to-end on a laptop.

## Bring it up

```
docker compose -f deploy/local/docker-compose.yaml up -d --build
```

The first build takes a few minutes: every application service is
built from the shared recipe at `deploy/local/services.Dockerfile`
via a `SERVICE` / `MODULE` build-arg pair, and `uv sync` installs the
whole workspace editable inside each image.

## What runs

### Infrastructure

| Service     | Port(s)                              | Notes                                                                              |
|-------------|--------------------------------------|------------------------------------------------------------------------------------|
| `postgres`  | `5432`                               | 16-alpine; `wal_level=logical` so `postgres-cdc` can attach a slot. **Backs the control plane by default (M1)** via the named `pgdata` volume.   |
| `zookeeper` | `2181`                               | Confluent 7.6.1 (internal only).                                                   |
| `kafka`     | `9092`                               | Confluent 7.6.1; advertised as `kafka:9092` inside the network.                    |
| `vault`     | `8200`                               | File storage on the `vault_data` volume, so secrets survive restarts; self-unseals via `vault/bootstrap.sh`; token `cf-dev-token`. |
| `jaeger`    | `16686` (UI), `4317` gRPC, `4318` HTTP | OTLP receiver + UI in one container.                                             |
| `cognee`    | `8000`                               | Enterprise Memory sink for the ingestion lane. Only present when `CF_MEMORY_BACKEND=cognee` (the `up.sh` default) — see "Memory backend" below. |

### Memory backend

The ingestion lane's terminal sink is chosen per-deployment, not in
code. `up.sh` reads `CF_MEMORY_BACKEND` and layers the matching override
from `memory/`:

```
./deploy/local/up.sh                          # cognee (default)
CF_MEMORY_BACKEND=inmemory ./deploy/local/up.sh   # no external store
```

`cognee` runs a [Cognee](https://github.com/topoteretes/cognee) server
and sets `CF_INGEST_MEMORY_BACKEND=cognee` on the worker; `inmemory`
layers nothing and chunks stay inside the worker process.

Cognee's graph building runs on AWS Bedrock (Claude for extraction,
Titan for embeddings), so it needs AWS credentials in
`deploy/local/.env` — copy `.env.example` and fill them in. Without
them documents are still stored, but `cognify` fails server-side by
design, leaving the ingest itself unaffected. Note that supplying AWS
credentials is also why Cognee is built rather than pulled here; see
`memory/cognee.Dockerfile`.

Adding a different service tomorrow is a sibling
`memory/docker-compose.<name>.yaml` plus a builder in
`ingestion.memory_backend`. Background and trade-offs:
`docs/connectors/sink_webhook.md`.

### Webhook → memory receiver (optional)

The ingestion lane above is the normal way into Enterprise Memory. A
second, event-driven way exists for consumers whose trigger is a webhook
rather than a schedule: `ingestion-webhook-sink` accepts a signed
`EventEnvelope` from `northbound-webhooks` and runs its records through
the same governed pipeline (chunking, DLP, classification, citations).

Off by default — it needs a shared secret and is inert without a
subscription pointing at it:

```
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh
```

Set `CF_WEBHOOK_SINK_SECRET` in `deploy/local/.env` to the same value as
the subscription's `secret`, or the receiver refuses to boot and every
delivery would be a 401. It publishes no host port; the sender reaches it
at `http://ingestion-webhook-sink:8093/hooks/cf`.

An event never carries document bytes — a 29.5 MiB PDF is ten times what
the event plane will buffer — so the receiver fetches each body from the
source itself through the connector's `fetch_capability`, which is why it
gets the same control-plane and Vault wiring as the worker. Object size
therefore does not bound what can be ingested; `CF_INGEST_BODY_MAX_BYTES`
(64 MiB) bounds one document, because text extraction needs the whole
file.

Graph building is opt-in on this path (`CF_INGEST_SINK_COGNIFY=1`):
objects fetched whole are large, and `cognify` over a 2,700-chunk PDF is
slow and bills real Bedrock tokens. Documents still land and are
searchable by content.

Setup, the delivery status-code contract, and why a subscription cannot
point at Cognee directly: `docs/connectors/sink_webhook.md` §7.

### Application services

Every service below runs from the same image recipe and is booted
via `python -m <module>`. Each implements a `--check` flag that
builds its composition and exits 0 without binding a port — the
Docker healthcheck uses this to prove wiring succeeds.

| Service                 | URL                       | Module                    | Env prefix              |
|-------------------------|---------------------------|---------------------------|-------------------------|
| `control-plane-api`     | http://localhost:8080     | `control_plane_api`       | `CF_CONTROL_`           |
| `northbound-rest`       | http://localhost:8081     | `northbound_rest`         | `CF_NR_`                |
| `northbound-events`     | http://localhost:8082     | `northbound_events`       | `CF_NORTHBOUND_EVENTS_` |
| `northbound-webhooks`   | http://localhost:8083     | `northbound_webhooks`     | `CF_WEBHOOKS_`          |
| `northbound-mcp`        | http://localhost:8084     | `northbound_mcp`          | `CF_MCP_`               |
| `approvals`             | http://localhost:8085     | `approvals`               | `CF_APPROVALS_`         |
| `policy-plane`          | http://localhost:8086     | `policy_plane`            | `CF_POLICY_`            |
| `dlp`                   | http://localhost:8087     | `dlp`                     | `CF_DLP_`               |
| `dlq-replay`            | http://localhost:8088     | `dlq_replay`              | `CF_DLQ_`               |
| `schema-registry-proxy` | http://localhost:8089     | `schema_registry_proxy`   | `CF_SCHEMA_`            |
| `scheduler`             | http://localhost:8090     | `scheduler`               | `CF_SCHEDULER_`         |
| `runtime-worker`        | (no HTTP; background loop)| `runtime_worker`          | `CF_WORKER_`            |
| `web-console`           | http://localhost:8091     | (TanStack Start / Node)   | `VITE_API_BASE_URL`     |
| `southbound-events`     | http://localhost:8093     | `southbound_events`       | `CF_SOUTHBOUND_`        |

`southbound-events` drains inbound vendor events (landscape row L2). In
production its source is an SQS queue in the *client's* AWS account; there
is no SQS locally, so it starts with an in-memory source and is driven
through `POST /v1/inbound/replay`. See
[`services/southbound-events/README.md`](../../services/southbound-events/README.md).

### Services deliberately NOT included

* `ingestion` — a library today (protocols + in-process runner). The
  Temporal adapter will land as its own compose entry.
* `eval-harness` — CLI-invoked; not a long-running service.

## The web console

The TanStack Start console at `web-console/` is built by its own
Dockerfile (Node / Nitro, not the shared Python recipe) and served
on `http://localhost:8091`. Because Vite bakes the API URL into the
client bundle at build time, the compose entry passes
`VITE_API_BASE_URL=http://localhost:8080` as a build arg — change it
and rebuild (`docker compose build web-console`) if you point the
console at a different control plane.

Open it once the stack is up:

```
open http://localhost:8091   # or xdg-open on Linux
```

## Talking to a running service

Every ASGI service exposes `GET /healthz` (some also `GET /readyz`).
For local iteration, bypass the container and run the service on the
host:

```
uv run --extra dev python -m control_plane_api
```

The `cf run --local` CLI still prints the resolved compose wiring so
you can copy-paste connection strings, or run in `--dry-run` mode if
Docker isn't available (e.g. in CI).

## State (durability)

As of M1 (`docs/connectors/memory_connector_integration.md`), the local harness
boots the **control plane against Postgres by default**. On `up`, a
one-shot `control-plane-migrate` init container runs
`alembic upgrade head` against the `cf` database and exits 0;
`control-plane-api` then starts only once that migration has completed
(`depends_on: { control-plane-migrate: { condition:
service_completed_successfully } }`). This keeps the API pod stateless
and mirrors how migrations run as a `Job` in k8s.

Data lives in the named `pgdata` volume, so the control-plane surface
(packages, connector instances, checkpoints, PATs, audit, RBAC,
graduation, rings, MCP policies) **survives `docker compose down` and
service restarts**. Wipe it with `down -v` for a clean-slate boot.

> Escape hatch: set `CF_CONTROL_DATABASE_URL: ""` on `control-plane-api`
> to fall back to the ephemeral in-memory repository (state evaporates
> on restart). Some satellites (webhooks, DLQ, approvals,
> northbound-rest connections) are still in-memory only — those land in
> later milestones (M2–M5).

## Common tweaks

* The control plane is Postgres-backed by default (see **State**
  above). To run it ephemerally, set `CF_CONTROL_DATABASE_URL: ""` on
  the `control-plane-api` service (and it's harmless to leave the
  `control-plane-migrate` container in place — it just migrates an
  unused database).
* Seed `northbound-rest` with a few connections without booting the
  control plane by mounting a JSON file into the container and setting
  `CF_NR_CONNECTIONS_FILE=/path/to/file.json`.
* Give `runtime-worker` something to consume by setting
  `CF_WORKER_KAFKA_CONNECTORS` to a comma-separated list of installed
  plugin entry-point names.

## Not for production

The Vault root token is public in this file, Kafka has no auth, and
several services default to in-memory backends. **Never** point
production traffic at this harness.

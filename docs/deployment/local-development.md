# 1. Local development (single-command harness)

The fastest way to run the entire platform on a laptop. `deploy/local/up.sh`
brings up every service plus its infrastructure (Postgres, Kafka, Vault,
Temporal, Keycloak, Jaeger, Prometheus, and — by default — a Cognee memory
server) as one Docker Compose stack, with real OIDC/JWT auth wired in.

> Source of truth: [`deploy/local/README.md`](../../deploy/local/README.md)
> and `deploy/local/up.sh`.

## 1.1 Prerequisites

- Docker + Docker Compose v2.
- `git`, `bash`, `curl`, `python3`.
- (Optional) AWS credentials with `bedrock:InvokeModel` in `deploy/local/.env`
  if you want Cognee to build the knowledge graph (otherwise documents still
  land and are searchable; only `cognify` is skipped).

## 1.2 Bring it up

```bash
# from the repo root
./deploy/local/up.sh
```

What `up.sh` does, in order:

1. `docker compose down --remove-orphans` — stops any previous stack.
2. Builds every service image from the shared recipe
   `deploy/local/services.Dockerfile` (first build takes a few minutes; `uv sync`
   installs the whole workspace editable inside each image).
3. Starts the stack with the **base** compose file layered with the
   **keycloak** override and the selected **memory backend** override, and the
   `temporal` profile enabled.
4. Seeds the dev Vault with connector credentials (`fixtures/seed-vault.sh`).
5. Prints the console / Keycloak / Temporal / Cognee URLs and `docker compose ps`.

When it finishes you should see the banner:

```
>> stack is up:
     console   http://localhost:8091
     keycloak  http://localhost:8380  (admin/admin)
     temporal  http://localhost:8233  (Web UI)
     cognee    http://localhost:8000/docs  (memory sink)
```

### Variants

```bash
./deploy/local/up.sh --fresh                 # also wipe the Keycloak realm volume
                                             # (re-imports keycloak/realm-cf.json)
CF_MEMORY_BACKEND=inmemory ./deploy/local/up.sh   # no external memory service
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh       # also start the webhook→memory receiver
```

`--fresh` only wipes the **IdP realm** volume; tenants, connections, PATs, RBAC,
etc. live in the `pgdata` Postgres volume and survive it. For a full clean slate
use `./deploy/local/down.sh` then `up.sh` (see §1.9).

## 1.3 What runs

### Infrastructure

| Service | Port(s) | Notes |
|---------|---------|-------|
| `postgres` | 5432 | Backs the control plane (and the other stateful services) via the `pgdata` volume. `wal_level=logical`. User/pass `cf/cf`, db `cf`. |
| `demo-postgres` | 5433 | Separate DB for the `postgres-cdc` demo connector. |
| `zookeeper` | 2181 | Kafka coordination (internal). |
| `kafka` | 9092 | Advertised as `kafka:9092` inside the network. No auth (dev only). |
| `vault` | 8200 | File storage on `vault_data`, self-unseals via `vault/bootstrap.sh`. Root token `cf-dev-token`. |
| `temporal` | 7233 (gRPC), 8233 (Web UI) | Durable backbone for the ingestion lane (`temporal` profile). |
| `jaeger` | 16686 (UI), 4317/4318 (OTLP) | Traces from every service. |
| `prometheus` | 9090 | Metrics + recording/alerting rules. |
| `alertmanager` | 9093 | Alert routing. |
| `keycloak` | 8380 | OIDC IdP; admin `admin/admin`; realm `cf`. |
| `cognee` | 8000 | Enterprise Memory sink (only when `CF_MEMORY_BACKEND=cognee`, the default). |

### Application services

Each runs from the same image via `python -m <module>` and exposes
`GET /healthz` (most also `GET /readyz`).

| Service | URL | Module | Env prefix |
|---------|-----|--------|-----------|
| `control-plane-api` | http://localhost:8080 | `control_plane_api` | `CF_CONTROL_` |
| `northbound-rest` | http://localhost:8081 | `northbound_rest` | `CF_NR_` |
| `northbound-events` | http://localhost:8082 | `northbound_events` | `CF_NORTHBOUND_EVENTS_` |
| `northbound-webhooks` | http://localhost:8083 | `northbound_webhooks` | `CF_WEBHOOKS_` |
| `northbound-mcp` | http://localhost:8084 | `northbound_mcp` | `CF_MCP_` |
| `approvals` | http://localhost:8085 | `approvals` | `CF_APPROVALS_` |
| `policy-plane` | http://localhost:8086 | `policy_plane` | `CF_POLICY_` |
| `dlp` | http://localhost:8087 | `dlp` | `CF_DLP_` |
| `dlq-replay` | http://localhost:8088 | `dlq_replay` | `CF_DLQ_` |
| `schema-registry-proxy` | http://localhost:8089 | `schema_registry_proxy` | `CF_SCHEMA_` |
| `scheduler` | http://localhost:8090 | `scheduler` | `CF_SCHEDULER_` |
| `web-console` | http://localhost:8091 | TanStack Start / Node | `VITE_*` |
| `southbound-events` | http://localhost:8093 | `southbound_events` | `CF_SOUTHBOUND_` |
| `runtime-worker` | (no HTTP; Kafka loop) | `runtime_worker` | `CF_WORKER_` |
| `ingestion-worker` | (internal) | `ingestion` (Temporal) | `CF_INGEST_` |
| `ingestion-webhook-sink` | (internal `:8093/hooks/cf`) | `ingestion.webhook_sink` | `CF_INGEST_SINK_` |
| `retry-orchestrator` | (no HTTP) | `retry_orchestrator` | `CF_RETRY_` |
| `package-seeder` | (one-shot) | `package_seeder` | `CF_SEEDER_` |

## 1.4 The `.env` file

Compose auto-loads `deploy/local/.env` (it sits beside the compose file), so
every `${VAR}` resolves from there with no `export`. Nothing *requires* it — a
fresh clone boots without it — but you'll want it for:

```bash
cp deploy/local/.env.example deploy/local/.env
```

Key values (full list in `.env.example`):

| Var | Purpose |
|-----|---------|
| `CF_INGEST_CONTROL_TOKEN` | Platform-admin PAT the ingestion worker / seeder present to the keycloak-mode control plane. See [users-and-auth.md](./users-and-auth.md#4-personal-access-tokens-pats). |
| `CF_MEMORY_BACKEND` | `cognee` (default) or `inmemory`. |
| `CF_WEBHOOK_SINK_SECRET` | Shared HMAC secret for the webhook→memory receiver; must equal the subscription's secret. |
| `CF_INGEST_SINK_COGNIFY` | `1` to build the graph for webhook-delivered docs (slow, bills Bedrock). |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_REGION` | Cognee's Bedrock LLM + embeddings. |

> **Connector credentials do NOT go in `.env`.** They are seeded into Vault from
> `fixtures/vault-secrets.local.env` — see [connections.md](./connections.md#4-seeding-secrets-into-vault).

## 1.5 The memory backend (ingestion sink)

The ingestion lane's terminal sink is chosen per-deployment, not in code.
`up.sh` reads `CF_MEMORY_BACKEND` and layers the matching override from
`deploy/local/memory/`:

- `cognee` (default) — runs a Cognee server on `http://localhost:8000` and sets
  `CF_INGEST_MEMORY_BACKEND=cognee` on the worker.
- `inmemory` — layers nothing; chunks stay inside the worker process.

Cognee's graph building uses AWS Bedrock (Claude for extraction, Titan for
embeddings), so it needs AWS credentials in `.env`. Without them documents are
still stored; only `cognify` fails server-side, which does not affect the
ingest.

## 1.6 The webhook → memory receiver (optional)

A second, event-driven path into Enterprise Memory:
`northbound-webhooks` signs an `EventEnvelope` and delivers it to
`ingestion-webhook-sink`, which runs the records through the same governed
pipeline (chunking, DLP, classification).

```bash
# 1. set the shared secret (>= 32 chars) in deploy/local/.env
echo 'CF_WEBHOOK_SINK_SECRET=cf-local-webhook-sink-secret-0000000000' >> deploy/local/.env
# 2. start the stack with the receiver enabled
CF_WEBHOOK_SINK=1 ./deploy/local/up.sh
```

The receiver publishes no host port; the sender reaches it at
`http://ingestion-webhook-sink:8093/hooks/cf`. It refuses to boot without
`CF_WEBHOOK_SINK_SECRET`, and the secret must match the webhook subscription's
`secret` or every delivery is a 401 and lands in the dead-letter queue.

Full design, the delivery status-code contract, and why a subscription cannot
point at Cognee directly: [`docs/connectors/sink_webhook.md`](../connectors/sink_webhook.md).

## 1.7 Verifying the stack

```bash
# every container healthy?
docker ps --format '{{.Names}}\t{{.Status}}' | sort

# core health checks
curl -s localhost:8080/healthz          # control-plane-api
curl -s localhost:8081/healthz          # northbound-rest
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/docs   # cognee -> 200

# mint a token and hit an authenticated endpoint (keycloak mode)
TOKEN=$(curl -s -X POST http://localhost:8380/realms/cf/protocol/openid-connect/token \
  -d grant_type=password -d client_id=cf-console -d client_secret=cf-console-secret \
  -d username=acme-user -d password=acme123 -d scope=openid \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s -H "Authorization: Bearer $TOKEN" localhost:8080/v1/connectors | python3 -m json.tool
```

Open the console: `open http://localhost:8091` (log in as `acme-user` / `acme123`).

## 1.8 Next steps

1. **Create a user / tenant** → [users-and-auth.md](./users-and-auth.md).
2. **Create a connection** → [connections.md](./connections.md).

## 1.9 Stopping / resetting

```bash
./deploy/local/down.sh          # stop; keep volumes (state survives)
docker compose -f deploy/local/docker-compose.yaml \
  -f deploy/local/keycloak/docker-compose.keycloak.yaml \
  -f deploy/local/memory/docker-compose.cognee.yaml \
  --profile temporal --profile webhook-sink down -v   # wipe volumes too
```

## 1.10 Troubleshooting

**Vault unseal race on a cold `up.sh`.** On some machines Vault's bootstrap
tries to unseal before the server is listening and the container exits (2),
cascading to services that depend on it (`runtime-worker`, `ingestion-worker`,
`northbound-mcp`, `northbound-rest`, `web-console`, `southbound-events`). It's
transient. Recover without a full rebuild:

```bash
cd deploy/local
docker compose -f docker-compose.yaml -f keycloak/docker-compose.keycloak.yaml \
  -f memory/docker-compose.cognee.yaml up -d vault
# wait for "vault-bootstrap: ready" in: docker logs local-vault-1
docker compose -f docker-compose.yaml -f keycloak/docker-compose.keycloak.yaml \
  -f memory/docker-compose.cognee.yaml --profile temporal --profile webhook-sink up -d
```

**`401` on machine-to-machine calls in keycloak mode.** `CF_INGEST_CONTROL_TOKEN`
is empty. Mint a platform PAT (see [users-and-auth.md](./users-and-auth.md#4-personal-access-tokens-pats)),
put it in `.env`, and restart the ingestion worker.

**Nothing appears in Cognee after a run.** Confirm the memory backend is
`cognee` (`curl` the sink's `/readyz`), and remember large objects (e.g. a
29.5 MiB PDF) are ingested in the background and take a few minutes.

**Running a single service on the host** (fast iteration, bypasses the container):

```bash
uv run --extra dev python -m control_plane_api
```

> **Not for production.** The Vault root token is public in this stack, Kafka has
> no auth, and several satellites default to in-memory. Never point production
> traffic at this harness — see [kubernetes.md](./kubernetes.md).

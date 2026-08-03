# 2. Docker (plain Compose, without `up.sh`)

`up.sh` is a convenience wrapper. This page shows how to drive the stack with
raw `docker compose`, how the images are built, and what to change when you
self-host on a Docker VM rather than a laptop.

## 2.1 How the images are built

Every Python service is built from **one** shared recipe,
`deploy/local/services.Dockerfile`, parameterised by build args:

- `SERVICE` — the workspace package directory (e.g. `control-plane-api`).
- `MODULE` — the Python module run with `python -m <MODULE>` (e.g. `control_plane_api`).
- `PORT` — the port the service binds.

`uv sync --frozen` installs the whole workspace editable into each image, so all
services share a layer cache and build quickly after the first time. The
`web-console` is the exception: it uses its own Node/Nitro Dockerfile
(`web-console/Dockerfile`) and bakes `VITE_API_BASE_URL` at build time.

Cognee uses `deploy/local/memory/cognee.Dockerfile` (the base image plus `boto3`
+ `s3fs` for Bedrock/S3 access), which is why it is *built* rather than pulled.

Build everything (or one service):

```bash
docker compose -f deploy/local/docker-compose.yaml build
docker compose -f deploy/local/docker-compose.yaml build control-plane-api
```

## 2.2 Compose file layering

The stack is composed from three files that merge in order:

| File | Adds |
|------|------|
| `deploy/local/docker-compose.yaml` | Base: all services, infra, the `temporal`, `webhook-sink`, and `demo` profiles. **Auth defaults to `dev` (header-trust).** |
| `deploy/local/keycloak/docker-compose.keycloak.yaml` | Keycloak IdP + flips `control-plane-api` / `northbound-mcp` / `web-console` into **keycloak (JWT) auth mode**. |
| `deploy/local/memory/docker-compose.<backend>.yaml` | The Enterprise Memory sink (`cognee` or nothing for `inmemory`). |

### Base only (dev auth, no Temporal)

```bash
docker compose -f deploy/local/docker-compose.yaml up -d --build
```

No bearer token is required in this mode: identity comes from optional
`X-CF-Tenant` / `X-CF-Principal` headers (see [users-and-auth.md](./users-and-auth.md#1-authentication-modes)).
This is the simplest way to script the API.

### Full parity with `up.sh` (keycloak + cognee + temporal + webhook sink)

```bash
cd deploy/local
CF_WEBHOOK_SINK_SECRET=... docker compose \
  -f docker-compose.yaml \
  -f keycloak/docker-compose.keycloak.yaml \
  -f memory/docker-compose.cognee.yaml \
  --profile temporal --profile webhook-sink \
  up -d --build
```

### Profiles

| Profile | Brings up |
|---------|-----------|
| `temporal` | `temporal` server + `ingestion-worker` (durable ingestion lane). |
| `webhook-sink` | `ingestion-webhook-sink` (needs `CF_WEBHOOK_SINK_SECRET`). |
| `demo` | `demo-generator` for the postgres-cdc demo. |

Start just one service (and its dependencies):

```bash
docker compose -f docker-compose.yaml --profile temporal up -d control-plane-api
```

## 2.3 Migrations

Databases are migrated by one-shot `*-migrate` containers, **not** by the apps
at startup. Each runs `alembic upgrade head` against the shared Postgres and
exits 0; the corresponding app blocks (`depends_on: condition:
service_completed_successfully`) until it does.

| Migrate container | DB URL env | Blocks |
|-------------------|-----------|--------|
| `control-plane-migrate` | `CF_CONTROL_DATABASE_URL` | `control-plane-api` |
| `northbound-rest-migrate` | `CF_NR_DATABASE_URL` | `northbound-rest` |
| `northbound-webhooks-migrate` | `CF_WEBHOOKS_DATABASE_URL` | `northbound-webhooks` |
| `approvals-migrate` | `CF_APPROVALS_DATABASE_URL` | `approvals` |
| `dlq-replay-migrate` | `CF_DLQ_DATABASE_URL` | `dlq-replay` |
| `southbound-events-migrate` | `CF_SOUTHBOUND_DATABASE_URL` | `southbound-events` |
| `retry-orchestrator-migrate` | `CF_RETRY_DATABASE_URL` | `retry-orchestrator` |

All default to `postgresql+asyncpg://cf:cf@postgres:5432/cf` locally. Migrations
are idempotent — re-running against an already-migrated DB is a no-op. This is
deliberately the same shape migrations take as Kubernetes `Job`s (see
[kubernetes.md](./kubernetes.md#4-database-migrations-as-jobs)).

## 2.4 State & durability

The control plane is Postgres-backed by default; state (packages, connector
instances, checkpoints, PATs, audit, RBAC, tenants) lives in the named `pgdata`
volume and **survives `docker compose down`**. Use `down -v` to wipe.

> Escape hatch: set `CF_CONTROL_DATABASE_URL=""` on `control-plane-api` to fall
> back to the ephemeral in-memory repository (state evaporates on restart).

## 2.5 Self-hosting on a Docker VM (production-ish)

The local files are a good starting point but assume laptop defaults. For a
real single-host Docker deployment, change the following:

1. **Secrets & identity — replace every dev credential.**
   - Vault: do not use the dev root token `cf-dev-token` or auto-unseal-in-container.
     Point services at a real Vault (`CF_*_VAULT_ADDR`, `CF_*_VAULT_TOKEN` or an
     auth method) with proper unseal/seal management.
   - Keycloak: change `admin/admin`, use a persistent DB for Keycloak, run behind
     TLS, and set real client secrets (`cf-console-secret`, `cf-admin-secret`).
   - Postgres: change `cf/cf`, use managed or backed-up storage.
2. **Turn on auth.** Use the keycloak override (or set `CF_CONTROL_AUTH_MODE=keycloak`
   and `CF_MCP_AUTH_MODE=keycloak`) so every `/v1/*` call requires a JWT/PAT.
3. **TLS termination.** Put a reverse proxy (Traefik/Caddy/nginx) in front of
   `control-plane-api` (8080), `northbound-rest` (8081), `northbound-mcp` (8084),
   and `web-console` (8091). Rebuild the console with the public
   `VITE_API_BASE_URL`.
4. **Kafka.** The local broker has no auth. Use a secured broker (SASL/TLS) and
   set `CF_*_KAFKA_BOOTSTRAP_SERVERS` accordingly.
5. **Pin images.** Build and push tagged images to a registry instead of building
   on the host; reference them by digest in a production compose override.
6. **Resource limits & restart policy.** Add `deploy.resources` / `restart:
   unless-stopped` (already set on most services) and health-gated startup.
7. **Observability.** Point `OTEL_EXPORTER_OTLP_ENDPOINT` at your collector and
   scrape `/metrics` with your Prometheus.

Beyond a single host, prefer Kubernetes — the services are already stateless
(state is in Postgres/Kafka/Vault), migrations are one-shot jobs, and the
`runtime-worker` has a KEDA autoscaler ready. See [kubernetes.md](./kubernetes.md).

## 2.6 Next steps

- **Create a user / tenant** → [users-and-auth.md](./users-and-auth.md).
- **Create a connection** → [connections.md](./connections.md).

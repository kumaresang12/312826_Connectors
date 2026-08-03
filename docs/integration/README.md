# External integrations

The platform depends on three external systems. Each is wired **entirely through
environment variables** — no code change is needed to point at a different
instance. This folder documents each integration point and the exact steps to
repoint it at your own (staging/production) system.

| # | System | Role | Consumed by | Guide |
|---|--------|------|-------------|-------|
| 1 | **Keycloak** (OIDC IdP) | Authentication: issues the JWTs every `/v1/*` call carries; the `cf_tenant` claim selects the tenant. | `control-plane-api`, `northbound-mcp`, `web-console` | [`keycloak.md`](./keycloak.md) |
| 2 | **Temporal** | Durable orchestration for the ingestion lane (backfills survive worker death, resume from the last page cursor). | `ingestion-worker` | [`temporal.md`](./temporal.md) |
| 3 | **Cognee** (Enterprise Memory sink) | Terminal sink of the ingestion lane: stores documents + builds the knowledge graph for retrieval. | `ingestion-worker`, `ingestion-webhook-sink` | [`cognee.md`](./cognee.md) |

## The one rule

**Configuration lives outside the code.** Every one of these is selected by
env vars (`CF_CONTROL_KEYCLOAK_*`, `CF_MCP_KEYCLOAK_*`, `VITE_OIDC_*`,
`TEMPORAL_*`, `CF_INGEST_MEMORY_BACKEND` + `CF_INGEST_COGNEE_*`). To move to
another instance you change env (and, for the console, rebuild — Vite bakes its
config at build time), then restart. The only exceptions are called out
explicitly in each guide (e.g. Temporal Cloud mTLS needs a small change to the
client `connect()` helper).

## Where the local defaults come from

| System | Local service | Override file |
|--------|---------------|---------------|
| Keycloak | `keycloak` (host `:8380`, realm `cf`) | `deploy/local/keycloak/docker-compose.keycloak.yaml` |
| Temporal | `temporal` dev server (`:7233` gRPC, `:8233` UI) | base `deploy/local/docker-compose.yaml` (`temporal` profile) |
| Cognee | `cognee` (`:8000`) | `deploy/local/memory/docker-compose.cognee.yaml` |

Read the per-system guide for the full variable list and a step-by-step
"point at another instance" runbook. Start with [`keycloak.md`](./keycloak.md) —
it is the most involved because a new IdP must be shaped to match the realm
contract (clients, client scopes, the `cf_tenant` claim, and audiences).

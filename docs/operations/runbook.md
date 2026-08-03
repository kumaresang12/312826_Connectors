# Runbook — moving onto the r.ai enterprise stack

**Purpose:** replace the three pieces of infrastructure the connector
framework currently ships for itself — Keycloak, Postgres, and Temporal —
with the equivalents already running at Reinvention.ai.

**Status:** verified against the code on 2026-07-26. Every file reference
below was checked; the code-change items are real, not hypothetical.

**Related:** `docs/operations/Keycloak_switch.md` covers the narrower case of moving
to *another Keycloak*. Read it alongside §2 if r.ai's IdP is Keycloak;
this runbook covers the case where it may not be.

---

## 0. Is it plug-and-play?

Two of the three are. The third is not.

| Component | Verdict | What it costs |
|---|---|---|
| **Postgres** | Plug-and-play | Config only. Point 7 URLs at the new host, create a schema, run 7 migrations. |
| **Keycloak** | Config + a rebuild | Env vars on 2 services, plus a **web-console rebuild** (OIDC config is baked in at build time). One code change **only if** r.ai's IdP is not Keycloak-shaped — see §2.4. |
| **Temporal** | **Code change required** | `Client.connect()` has no TLS, mTLS, or API-key support. Any secured cluster — Temporal Cloud or self-hosted with TLS — cannot be reached until this is added. See §3.1. |

The single blocking item is Temporal. Everything else is configuration.

If ingestion is out of scope for the first cutover, you can skip §3
entirely and ship the other two — see §3.5 for how to turn the lane off
cleanly.

---

## 1. Postgres

### 1.1 What the platform actually needs

Less than you might expect. The platform database uses **no extensions,
no logical replication, no LISTEN/NOTIFY, no advisory locks**, and
portable `JSON` rather than `JSONB`. Standard DDL and DML on one schema
is the whole requirement.

Two things that look like requirements but are not:

- `wal_level=logical` is set on the local Postgres container
  (`deploy/local/docker-compose.yaml`). **No platform service uses it.**
  Do not ask the r.ai DBA for it.
- The `postgres-cdc` connector does need replication slots and a
  `REPLICATION` role — but against the **customer's** database, never the
  platform's. Keep those two conversations separate.

### 1.2 Services and their connection URLs

Seven services hold a Postgres connection. Each takes a URL from its own
env var, and each rewrites the scheme to `postgresql+asyncpg://`
internally, so a plain `postgresql://` URL is accepted.

| Service | Env var | Tables owned |
|---|---|---|
| control-plane-api | `CF_CONTROL_DATABASE_URL` | `tenants`, `roles`, `role_bindings`, `packages`, `package_versions`, `secret_refs`, `audit_log`, `graduation_records`, `ring_assignments`, `connector_instances`, `runs`, `checkpoints`, `pats`, `feature_flags` |
| northbound-rest | `CF_NR_DATABASE_URL` | `connections` |
| northbound-webhooks | `CF_WEBHOOKS_DATABASE_URL` | `subscriptions` |
| approvals | `CF_APPROVALS_DATABASE_URL` | `approval_requests`, `approval_decisions` |
| dlq-replay | `CF_DLQ_DATABASE_URL` | `dlq_items` |
| southbound-events | `CF_SOUTHBOUND_DATABASE_URL` | `inbound_seen_events` |
| retry-orchestrator | `CF_RETRY_DATABASE_URL` | `retry_runs` |

No table name collides with another service's, so all seven can share one
schema.

### 1.3 Why a shared schema works

Six of the seven Alembic projects already set a **custom version table**
(`alembic_version_northbound_rest`, `alembic_version_approvals`, and so
on) precisely because the local stack points them all at one database.
control-plane-api keeps the default `alembic_version`. So the seven
migration histories coexist without stepping on each other — this was
designed for, not accidental.

No service sets `version_table_schema` or `MetaData(schema=...)`, which
is what makes the `search_path` approach below config-only.

### 1.4 Steps

**Ask the DBA for:**

```sql
CREATE SCHEMA connector_framework;
CREATE ROLE cf_app WITH LOGIN PASSWORD '<secret>';
GRANT USAGE, CREATE ON SCHEMA connector_framework TO cf_app;
ALTER ROLE cf_app SET search_path TO connector_framework;
```

Setting `search_path` on the role is the cleanest option: no application
URL carries schema knowledge, and every table plus all seven Alembic
version tables land in the right place automatically.

If role-level `search_path` is not permitted, put it on each URL instead:

```
postgresql+asyncpg://cf_app:<secret>@rai-pg:5432/<db>?options=-csearch_path=connector_framework
```

**Then run the seven migrations.** Order does not matter and they can run
in parallel — there are no cross-service foreign keys:

```bash
for svc in control-plane-api northbound-rest northbound-webhooks \
           approvals dlq-replay southbound-events retry-orchestrator; do
  (cd services/$svc && alembic upgrade head)
done
```

Each reads its own `*_DATABASE_URL` from the environment. In Kubernetes
this is one Job per service, mirroring the `*-migrate` init containers in
the local compose file.

**Then bootstrap the tenants.** Migrations create no rows. Tenants are
created over the API (`POST /v1/tenants`), and the tenant id must exactly
equal the `cf_tenant` claim your IdP will emit — see §2.2.

### 1.5 Gotchas

- **`southbound-events` treats an empty `CF_SOUTHBOUND_DATABASE_URL` as
  configured**, unlike the other six which coerce empty to unset. Set it
  properly or leave it out; do not set it to `""`.
- **A latent table collision exists.** `runtime-worker` defines its own
  `checkpoints` table with a different column layout to control-plane's.
  It is not wired to Postgres today (it uses in-memory checkpoints), but
  if SQL checkpoints are ever enabled against the shared schema, one of
  the two must be renamed first.
- Do not migrate the local `demo-postgres` container. It exists only to
  give the `postgres-cdc` connector something to read.

---

## 2. Keycloak → the r.ai IdP

### 2.1 How coupled is it, really

Only **two services verify JWTs**: `control-plane-api` and
`northbound-mcp`. Both use generic OIDC — a JWKS fetch and a standard
`iss`/`aud`/`exp` check via `python-jose`. There is **no Keycloak SDK and
no Keycloak Admin API call anywhere in application code**. The class is
named `KeycloakOIDCVerifier` and the env vars say `KEYCLOAK_`, but the
behaviour is vendor-neutral.

Everything else either trusts an `X-CF-Principal` header or authenticates
with a first-party platform PAT, neither of which involves the IdP.

### 2.2 The contract r.ai's IdP must satisfy

This is the whole integration. Access tokens must carry:

| Claim | Required value |
|---|---|
| `iss` | Exactly the configured issuer |
| `aud` | Contains `cf-control` for the REST/console plane, `cf-mcp` for the MCP plane |
| `cf_tenant` | **Exactly equal to** the `tenants.id` row in our database |
| `sub` | Stable principal id — used for audit and RBAC bindings |
| `scope` | Space-separated **string**. `platform:admin` for cross-tenant admins; `mcp:call:<connector>__<capability>` if the MCP scope gate is enabled |

The claim name `cf_tenant` is configurable per service, so if r.ai
already emits a tenant claim under another name, point at it rather than
asking them to add one.

### 2.3 Configuration

Set on **both** verifying services. Note that `AUTH_MODE` must be the
literal string `keycloak` even when the IdP is not Keycloak — it is the
name of the toggle, not a vendor check. Renaming it to `oidc` is a
cosmetic cleanup worth doing later.

```bash
# control-plane-api
CF_CONTROL_AUTH_MODE=keycloak
CF_CONTROL_KEYCLOAK_ISSUER=https://idp.reinvention.ai/<realm-or-tenant>
CF_CONTROL_KEYCLOAK_AUDIENCE=cf-control
CF_CONTROL_KEYCLOAK_JWKS_URI=<r.ai JWKS URL>
CF_CONTROL_KEYCLOAK_TENANT_CLAIM=cf_tenant
CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT=<r.ai token URL>
CF_CONTROL_KEYCLOAK_CLIENT_ID=<console client>
CF_CONTROL_KEYCLOAK_CLIENT_SECRET=<console secret>

# northbound-mcp
CF_MCP_AUTH_MODE=keycloak
CF_MCP_KEYCLOAK_ISSUER=https://idp.reinvention.ai/<realm-or-tenant>
CF_MCP_KEYCLOAK_AUDIENCE=cf-mcp
CF_MCP_KEYCLOAK_JWKS_URI=<r.ai JWKS URL>
CF_MCP_KEYCLOAK_TENANT_CLAIM=cf_tenant
```

**Set `JWKS_URI` and `TOKEN_ENDPOINT` explicitly.** Left empty they are
derived by appending Keycloak's `/protocol/openid-connect/certs` and
`/token` paths to the issuer, which is wrong for any other vendor.

### 2.4 The web console — a rebuild, and possibly a code change

The console's OIDC settings are **Vite build args, baked into the bundle
at image build time**. Changing IdP means rebuilding the image, not
restarting it:

```
VITE_OIDC_AUTHORITY   # issuer base URL
VITE_OIDC_CLIENT_ID
VITE_OIDC_REDIRECT_URI
VITE_OIDC_TENANT_CLAIM
VITE_API_BASE_URL
```

**The code change to check for:** `web-console/src/lib/auth/session.ts`
hardcodes Keycloak's URL layout for the two browser-facing endpoints —
`{authority}/protocol/openid-connect/auth` (line 266) and
`.../logout` (line 248). These are not env-configurable.

- If r.ai runs **Keycloak**, these paths are correct and nothing changes.
- If r.ai runs **Entra ID, Okta, Auth0, or anything else**, both must
  become configurable, or better, discovered from
  `{authority}/.well-known/openid-configuration`. Budget a small
  frontend change plus a rebuild.

**One more to verify:** the verifier reads scopes from the `scope` claim
as a space-separated string only. If r.ai emits an `scp` **array**
instead — Entra ID does — `libs/cf-auth/src/cf_auth/verifier.py` needs a
few lines to accept both. Ask for a sample token before assuming.

### 2.5 Machine-to-machine traffic

Service-to-service auth does **not** use the IdP. Three components
authenticate to the control plane with a platform PAT (`cfp_…`), which
works identically in both auth modes:

- `CF_MCP_CONTROL_TOKEN` — MCP → control-plane `:execute`
- `CF_INGEST_CONTROL_TOKEN` — ingestion worker bootstrap
- `CF_SEEDER_CONTROL_TOKEN` — package seeder

Mint these from the control plane after the first admin can log in. They
are unaffected by the IdP swap.

### 2.6 Identity provisioning

The local realm seeds three users (`platform-admin` on tenant `platform`,
`acme-user` on `acme-eu`, `beta-user` on `beta-us`). None of that carries
over. On r.ai's IdP you need, per tenant: users carrying the right
`cf_tenant` value, and a matching `tenants` row created through
`POST /v1/tenants`. Cross-tenant operators additionally need
`platform:admin` in their token scope.

---

## 3. Temporal

### 3.1 The blocking code change

Only one service uses Temporal at all: `services/ingestion`. It defines
one workflow (`CfIngestCorpusWorkflow`), one activity
(`cf_ingest_corpus`), and a set of schedules, all on task queue
`cf-ingestion`.

The connection is made in
`services/ingestion/src/ingestion/temporal_worker.py` (lines 295–304):

```python
async def connect(target_host: str, *, namespace: str = "default") -> Client:
    """Connect a Temporal client with the pydantic data converter."""

    return await Client.connect(
        target_host, namespace=namespace, data_converter=pydantic_data_converter
    )
```

There is no `tls=`, no `api_key=`, no client certificate, and no
`rpc_metadata`. This reaches an unauthenticated dev server and nothing
else. **Any production Temporal — Cloud or self-hosted with TLS — is
unreachable until this function grows those parameters** and the
corresponding env vars are added (none exist today).

The change itself is small and well-bounded: extend `connect()` to accept
TLS config and an optional API key, thread new `TEMPORAL_TLS_*` /
`TEMPORAL_API_KEY` settings through `__main__.py`, and pass them to
`Client.connect`. It is a contained piece of work, but it is a code
change and cannot be configured around.

### 3.2 What is configurable today

| Setting | Env var | Default |
|---|---|---|
| Frontend address | `TEMPORAL_TARGET` | `localhost:7233` (compose: `temporal:7233`) |
| Namespace | `TEMPORAL_NAMESPACE` | `default` |
| Task queue | *none* | `cf-ingestion`, hardcoded |

If r.ai has task-queue naming conventions, that constant needs to become
an env var too — a one-line change, but worth catching now.

### 3.3 Namespace prerequisites

- The namespace **must already exist**. The worker never registers one,
  which is correct for a managed cluster but means provisioning is on
  r.ai's side.
- Use a **dedicated namespace**, not `default`. Workflow IDs are
  deterministic (`ingest.{tenant}.{connector}.{corpus}`) and schedule IDs
  follow `cf-ingest-{tenant}-{connector}-{corpus}`. In a shared namespace
  those can collide with another team's workflows.
- **All workers on the `cf-ingestion` queue must use the same
  `pydantic_data_converter`.** A foreign worker polling that queue will
  fail to deserialise payloads.

### 3.4 The first-boot surprise

On its first connection to a new namespace, the worker reconciles
schedules with `trigger_immediately=True`. That means **every registered
corpus starts an ingestion backfill the moment the worker comes up** —
not at the next interval.

Plan for it: either bring the worker up with `CF_INGEST_SCHEDULE_ENABLED=false`
and enable schedules deliberately once you have watched one manual run,
or accept the backfill and size the window accordingly. Activities retry
indefinitely (`maximum_attempts=0`) with a 12-hour start-to-close
timeout, so a bad first run will keep retrying rather than fail fast.

Also note there are **no workflow versioning guards** (`patched` /
`get_version`) anywhere. Changing workflow code while executions are open
risks nondeterminism failures. For the first deployment into an empty
namespace this is a non-issue; it matters at the second deploy.

### 3.5 Deferring Temporal entirely

The ingestion lane is optional. Nothing in the connector runtime — the
Kafka dispatch path, the scheduler, retries, the control plane, MCP —
touches Temporal. If you want to cut over Keycloak and Postgres first:

**Unset `CF_CONTROL_INGESTION_URL`.** The `/v1/ingestion/*` endpoints
then return a clean `503 ingestion_not_configured`, which the console
degrades against gracefully.

Do not simply stop the worker while leaving that URL set — you get `502`s
instead of `503`s, which reads as an outage rather than a disabled
feature.

---

## 4. Cutover order

Sequence matters, because each step's verification depends on the last.

1. **Postgres.** Create schema and role, run the seven migrations, point
   the services at the new URLs, restart. Verify the stack is healthy
   while still on the old IdP — this isolates database problems from auth
   problems.
2. **Tenants.** Create `tenants` rows whose ids match the `cf_tenant`
   values r.ai will emit. Do this *before* the IdP switch, or the first
   login has nothing to bind to.
3. **IdP.** Set the env vars on the two verifying services, rebuild and
   redeploy the console with the new `VITE_OIDC_*` args, then mint fresh
   PATs for the three machine-to-machine consumers.
4. **Temporal.** Only after the TLS work in §3.1 lands. Bring the worker
   up with schedules disabled, run one manual trigger, then enable them.

### 4.1 Verification

After step 1:

```bash
curl -s http://<control-plane>/healthz
curl -s http://<control-plane>/readyz     # readiness includes the DB
```

After step 3, confirm the token contract end to end — a token that
verifies but carries the wrong `cf_tenant` will fail later and less
obviously:

```bash
# Should return only this tenant's connectors, never another's
curl -s http://<control-plane>/v1/connectors -H "Authorization: Bearer $TOKEN"
```

Then confirm tenant isolation explicitly by logging in as two users from
different tenants and checking that neither sees the other's connections.
This is the check that caught a real regression during local development,
so do not skip it.

After step 4:

```bash
curl -s http://<control-plane>/v1/ingestion/corpora -H "Authorization: Bearer $TOKEN"
```

### 4.2 Rollback

Each step reverts independently, which is the reason for the ordering.

- **Postgres** — point the URLs back. The old database is untouched by
  the migration, since the new schema is a separate namespace.
- **IdP** — revert the env vars and redeploy the previously built console
  image. Keep the prior image tag available; the console cannot be
  reverted by config alone.
- **Temporal** — unset `CF_CONTROL_INGESTION_URL` and stop the worker.
  In-flight workflows resume when it returns.

---

## 5. Open questions for r.ai

Answer these before starting; each one changes the work involved.

1. **Is the IdP Keycloak?** If not, the console needs the authorize and
   logout URLs made configurable (§2.4).
2. **Does it emit `scope` as a string or `scp` as an array?** The array
   form needs a verifier change (§2.4).
3. **Can it emit a tenant claim** whose value exactly matches our tenant
   ids, and can we choose the claim name?
4. **Is the Temporal cluster TLS or API-key secured?** Assume yes, which
   makes §3.1 a prerequisite rather than an option.
5. **Can we have a dedicated Temporal namespace,** and who provisions it?
6. **Will the DBA allow a role-level `search_path`,** or must schema
   qualification live in the connection URLs?

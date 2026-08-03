# 5. Creating a connection

A **connection** is everything a connector needs to reach one vendor account:
the connector package + version, non-secret config (endpoints, regions), and
**secret references** (`vault://…` pointers). Secrets themselves live in Vault;
the connection only stores pointers.

This page covers the concepts, seeding secrets into Vault, and the three ways to
create a connection, with copy-paste payloads for S3, ServiceNow, and GitHub.

> Prerequisite: a tenant exists and (in keycloak mode) you have a token with
> `connectors:write` — see [users-and-auth.md](./users-and-auth.md).

## 1. Two records, one concept

Creating a connection touches two stores, but you normally only call **one** API
(the control plane), which registers the other for you:

| Concept | Store / table | Key | Created by |
|---------|---------------|-----|-----------|
| **Connector instance** (what the console calls a "connection") | control-plane Postgres, `connector_instances` | `id` (UUID); unique `(tenant_id, name)` | `POST /v1/connectors` |
| **Northbound connection** (runtime registry the worker reads) | northbound-rest Postgres, `connections` | `name` (= `connection_id`) | auto-registered by the control plane; or `POST /v1/connections` directly |

`connector_instances` columns: `id, tenant_id, name, package_name,
package_version, display_name, default_capability, config (JSON), state,
created_at, updated_at`.
`connections` columns: `name, tenant, connector, connector_version,
config_values (JSON), secret_refs (JSON), created_at`.

On `POST /v1/connectors`, the control plane splits any `vault://` value out of
`config` into `secret_refs` and best-effort registers the northbound connection
with the same `connection_id = instance.name`. That name is also the path key
for action dispatch: `POST /v1/connections/{name}/actions/{capability}`.

## 2. How `vault://` references work

Config values that are secrets are written as references, not literals:

```
vault://secret/data/tenants/<tenant>/connectors/<package>/<connection>#<field>
```

- Mount: `secret` (KV v2), set by `CF_CONTROL_VAULT_KV_MOUNT`.
- The runtime worker resolves the reference against Vault at execution time
  (`CF_WORKER_VAULT_BROKER_URL` / `_TOKEN`); the dev token is `cf-dev-token`.
- The canonical path shape is
  `tenants/{tenant}/connectors/{connector}/{connection}` — see
  [`docs/connectors/connector_credentials.md`](../connectors/connector_credentials.md).

So the secret must **exist in Vault** before (or shortly after) you create the
connection.

## 3. Getting secrets into Vault

Three options, in increasing order of "production-ready":

### 3a. Web-console wizard (writes for you)

The `/connections/new` wizard can `POST /v1/secrets/material` with the plaintext
you type; the control plane writes it to Vault at the canonical path and returns
the `vault://` refs it then stores on the instance. Nothing else to do.

### 3b. `POST /v1/secrets/material` (API write-through)

```bash
curl -s -X POST http://localhost:8080/v1/secrets/material \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
        "tenant_id": "acme-eu",
        "connector": "servicenow",
        "connection": "acme-servicenow-dev",
        "values": { "password": "<plaintext>" },
        "register_refs": true
      }'
# -> { "path": "...", "refs": { "password": "vault://secret/data/tenants/acme-eu/connectors/servicenow/acme-servicenow-dev#password" } }
```

### 3c. Local fixtures (`seed-vault.sh`)

For the local stack, `up.sh` runs `deploy/local/fixtures/seed-vault.sh`, which
reads `deploy/local/fixtures/vault-secrets.local.env` (copy from `.example`) and
writes KV secrets for the demo connections:

| Env var | Vault path | Field(s) |
|---------|-----------|----------|
| `CF_S3_ACCESS_KEY_ID` / `CF_S3_SECRET_ACCESS_KEY` | `tenants/acme-eu/connectors/aws-s3/acme-s3-accenture` | access keys |
| `CF_GITHUB_BMADX_TOKEN` | `tenants/acme-eu/connectors/github/acme-bmadx` | `token` |
| `CF_SERVICENOW_PASSWORD` | `tenants/acme-eu/connectors/servicenow/acme-servicenow-dev` | `password` |
| `CF_BETA_*` | `tenants/beta-us/connectors/...` | per-connector |

> These fixtures seed **secrets only** — they do **not** create connector
> instances. Create the instance via the console or the API (below). Instances
> persist in the `pgdata` volume once created.

In production, prefer the Vault Agent injector / External Secrets Operator to put
secrets at the canonical path; the connection just references them.

## 4. Create a connection — three ways

### 4a. Web console (recommended for humans)

`http://localhost:8091` → **Connections → New**. A 4-step wizard:

1. **Package** — pick connector + version (`GET /v1/packages`, `…/versions`).
2. **Configure** — fill config fields and credentials.
3. **Save** — writes secrets (`POST /v1/secrets/material`) if you entered any,
   then `POST /v1/connectors`.
4. **Verify** — runs `:validate` and `:discover` against the new instance.

The tenant is your token's `cf_tenant` (or `dev` when OIDC is off).

### 4b. Control-plane API (recommended for automation)

`POST /v1/connectors` — creates the instance **and** registers the northbound
connection. `vault://` values in `config` are auto-split into `secret_refs`.

```bash
curl -s -X POST http://localhost:8080/v1/connectors \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d @s3-connection.json
```

Other instance verbs (same base path):

| Verb | Purpose |
|------|---------|
| `POST /v1/connectors/{id}:validate` | check config + credentials resolve |
| `POST /v1/connectors/{id}:discover` | list capabilities/resources |
| `POST /v1/connectors/{id}:execute` | run a capability |
| `PATCH /v1/connectors/{id}` | update config |
| `DELETE /v1/connectors/{id}` | delete + deregister northbound |

### 4c. northbound-rest directly (low-level)

If you're wiring the runtime registry yourself (e.g. without the control plane),
`POST /v1/connections` on port 8081. Idempotent upsert on `connection_id`.

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'Content-Type: application/json' -H 'x-cf-principal: dev-admin' \
  -d @s3-connection.northbound.json
```

Body: `{connection_id, tenant, connector, connector_version, config_values,
secret_refs}`. The response omits `config_values` and returns `secret_refs` as a
list of field names.

## 5. Example payloads

Published package versions: **`aws-s3` 0.1.0**, **`github` 0.2.0**,
**`servicenow` 0.3.0**.

### AWS S3 — control-plane (`POST /v1/connectors`)

```json
{
  "tenant_id": "acme-eu",
  "name": "acme-s3-accenture",
  "package_name": "aws-s3",
  "package_version": "0.1.0",
  "default_capability": "sync_objects",
  "config": {
    "region": "eu-west-2",
    "bucket": "accenture-demo-bucket",
    "prefix": "ingest/",
    "role_arn": "arn:aws:iam::123456789012:role/platform-s3-readonly",
    "role_session_name": "cf-s3-connector",
    "access_key_id": "vault://secret/data/tenants/acme-eu/connectors/aws-s3/acme-s3-accenture#access_key_id",
    "secret_access_key": "vault://secret/data/tenants/acme-eu/connectors/aws-s3/acme-s3-accenture#secret_access_key"
  }
}
```

Required config: `region`, `bucket`. `role_arn` is optional (STS AssumeRole);
`access_key_id` / `secret_access_key` are the secret fields. Equivalent
northbound-rest body:

```json
{
  "connection_id": "acme-s3-accenture",
  "tenant": "acme-eu",
  "connector": "aws-s3",
  "connector_version": "0.1.0",
  "config_values": {
    "region": "eu-west-2",
    "bucket": "accenture-demo-bucket",
    "prefix": "ingest/",
    "role_arn": "arn:aws:iam::123456789012:role/platform-s3-readonly"
  },
  "secret_refs": {
    "access_key_id": "vault://secret/data/tenants/acme-eu/connectors/aws-s3/acme-s3-accenture#access_key_id",
    "secret_access_key": "vault://secret/data/tenants/acme-eu/connectors/aws-s3/acme-s3-accenture#secret_access_key"
  }
}
```

### ServiceNow — control-plane

OAuth client-credentials:

```json
{
  "tenant_id": "acme-eu",
  "name": "acme-servicenow-dev",
  "package_name": "servicenow",
  "package_version": "0.3.0",
  "default_capability": "list_incidents",
  "config": {
    "instance_url": "https://dev12345.service-now.com",
    "auth_mode": "oauth",
    "grant_type": "client_credentials",
    "client_id": "your-oauth-client-id",
    "default_table": "incident",
    "page_size": 100,
    "client_secret": "vault://secret/data/tenants/acme-eu/connectors/servicenow/acme-servicenow-dev#client_secret"
  }
}
```

HTTP Basic auth (matches the `seed-vault.sh` `password` field):

```json
{
  "tenant_id": "acme-eu",
  "name": "acme-servicenow-dev",
  "package_name": "servicenow",
  "package_version": "0.3.0",
  "default_capability": "list_incidents",
  "config": {
    "instance_url": "https://dev12345.service-now.com",
    "auth_mode": "basic",
    "username": "admin",
    "default_table": "incident",
    "page_size": 100,
    "password": "vault://secret/data/tenants/acme-eu/connectors/servicenow/acme-servicenow-dev#password"
  }
}
```

### GitHub — control-plane

```json
{
  "tenant_id": "acme-eu",
  "name": "acme-github-eu",
  "package_name": "github",
  "package_version": "0.2.0",
  "default_capability": "list_issues",
  "config": {
    "owner": "octocat",
    "repo": "hello-world",
    "token": "vault://secret/data/tenants/acme-eu/connectors/github/acme-github-eu#token"
  }
}
```

Required config: `owner`, `repo`. `token` is optional for public repos; a
fine-grained PAT is required for private repos and higher rate limits.

## 6. Verify and use the connection

```bash
# validate config + credentials resolve
curl -s -X POST http://localhost:8080/v1/connectors/<instance_id>:validate \
  -H "Authorization: Bearer $TOKEN"

# confirm the northbound registry has it
curl -s http://localhost:8081/v1/connections \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# run a capability (async: returns a run_id; poll GET /v1/runs/{run_id})
curl -s -X POST http://localhost:8080/v1/connectors/<instance_id>:execute \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"capability":"sync_objects","input":{}}'
```

For end-to-end usage of each connector (MCP, REST, webhook, ingestion) see the
per-connector guides under [`docs/connectors/`](../connectors/) and the runnable
clients in [`clients/connectors/`](../../clients/connectors/).

## 7. Common pitfalls

- **`403` on create** — the tenant user has no RBAC binding. Bind them
  (`tenant-admin` or `tenant-operator`) — see
  [users-and-auth.md](./users-and-auth.md#7-rbac--granting-a-user-access-to-a-tenant).
- **`tenant_mismatch`** — you sent `X-CF-Tenant` alongside a JWT whose
  `cf_tenant` differs. Drop the header in keycloak mode.
- **Credentials fail at run time** — the `vault://` path doesn't exist or the
  worker can't reach Vault. Confirm the secret is at the canonical path and
  `CF_WORKER_VAULT_*` is set.
- **"multiple connections for connector X"** — a tenant has more than one
  instance of the same package; pass an explicit connection handle/name when
  dispatching.

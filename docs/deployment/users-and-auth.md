# 4. Users, tenants & auth

How identity works, how to **create a user**, a **tenant**, a **Personal Access
Token (PAT)**, and how to grant access with RBAC. Everything here is done once
after the stack is up, and applies to every deployment path.

## 1. Authentication modes

The control plane (`CF_CONTROL_AUTH_MODE`) and MCP (`CF_MCP_AUTH_MODE`) run in
one of two modes:

### `dev` — header-trust (base compose default)

No token required. Identity comes from optional headers:

- `X-CF-Tenant` (or `X-Tenant-Id`) → tenant, defaults to `dev`.
- `X-CF-Principal` → actor, defaults to `anonymous`.

RBAC and cross-tenant checks are **no-ops** — every caller is treated as a
platform admin. Great for scripting and CI; never use it on an exposed network.

```bash
curl -X POST http://localhost:8081/v1/connections \
  -H 'Content-Type: application/json' \
  -H 'x-cf-principal: dev-admin' \
  -H 'x-cf-tenant: dev' \
  -d '{ ... }'
```

### `keycloak` — production (the `up.sh` default)

Every `/v1/*` request must carry `Authorization: Bearer <jwt>`. The tenant is
taken from the token's `cf_tenant` claim; if an `X-Tenant-Id` header is also
present it **must** match. This is what the local stack runs after `up.sh`.

## 2. The seeded Keycloak realm (`cf`)

Defined in [`deploy/local/keycloak/realm-cf.json`](../../deploy/local/keycloak/realm-cf.json).
Keycloak runs on `http://localhost:8380` (admin console `admin` / `admin`).

**Clients**

| clientId | secret | Scopes | Purpose |
|----------|--------|--------|---------|
| `cf-console` | `cf-console-secret` | `cf-tenant-scope`, `profile`, `email` | Tenant users + the `/v1/auth/token` broker. No admin. |
| `cf-admin` | `cf-admin-secret` | above **+ `platform:admin`** | Platform operators: create tenants, cross-tenant bindings. |

Both are confidential clients with **direct access grants** (password flow) and
**standard flow** (console OIDC) enabled. Access tokens live 900s.

**Seeded users**

| Username | Password | `cf_tenant` claim | Email |
|----------|----------|-------------------|-------|
| `platform-admin` | `admin123` | `platform` | admin@cf.local |
| `acme-user` | `acme123` | `acme-eu` | user@acme.local |
| `beta-user` | `beta123` | `beta-us` | user@beta.local |

> Tenant isolation is driven by the **`cf_tenant` user attribute** (mapped to the
> `cf_tenant` JWT claim), not by Keycloak groups/roles. The `platform:admin`
> capability comes from the client scope on `cf-admin`, not from a realm role.

## 3. Creating a user

### 3.1 In the local realm import (dev)

Add another entry to the `users` array of
[`deploy/local/keycloak/realm-cf.json`](../../deploy/local/keycloak/realm-cf.json),
then re-import the realm:

```jsonc
{
  "username": "gamma-user",
  "enabled": true,
  "email": "user@gamma.local",
  "emailVerified": true,
  "attributes": { "cf_tenant": ["gamma-eu"] },   // <- the tenant this user belongs to
  "credentials": [{ "type": "password", "value": "gamma123", "temporary": false }]
}
```

```bash
./deploy/local/up.sh --fresh   # wipes the Keycloak realm volume and re-imports
```

### 3.2 Via the Keycloak Admin API / console (dev or prod)

For a running Keycloak (no re-import), create the user through the admin API.
Get an admin token, create the user, set a password, and set the `cf_tenant`
attribute:

```bash
KC=http://localhost:8380
ADMIN=$(curl -s -X POST "$KC/realms/master/protocol/openid-connect/token" \
  -d grant_type=password -d client_id=admin-cli \
  -d username=admin -d password=admin \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# create the user with the tenant attribute
curl -s -X POST "$KC/admin/realms/cf/users" \
  -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' \
  -d '{
        "username": "gamma-user",
        "enabled": true,
        "email": "user@gamma.local",
        "emailVerified": true,
        "attributes": { "cf_tenant": ["gamma-eu"] },
        "credentials": [{ "type": "password", "value": "gamma123", "temporary": false }]
      }'
```

In production, use your real IdP; the only hard requirement is that issued
tokens carry a **`cf_tenant`** claim (configurable via
`CF_CONTROL_KEYCLOAK_TENANT_CLAIM`) and the right audience (`cf-control` /
`cf-mcp`).

## 4. Creating a tenant

A Keycloak user's `cf_tenant` claim does **not** create a control-plane tenant
row — you must create it explicitly. Only the `dev` tenant is auto-created (by
the `package-seeder`).

Mint a **platform-admin** token, then `POST /v1/tenants`:

```bash
# platform-admin token (note the cf-admin client + platform:admin scope)
ADMIN_TOKEN=$(curl -s -X POST \
  http://localhost:8380/realms/cf/protocol/openid-connect/token \
  -d grant_type=password -d client_id=cf-admin -d client_secret=cf-admin-secret \
  -d username=platform-admin -d password=admin123 \
  -d scope='openid platform:admin' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# create the tenant (id must match the users' cf_tenant claim)
curl -s -X POST http://localhost:8080/v1/tenants \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"id":"gamma-eu","display_name":"Gamma EU"}'
```

- Endpoint: `POST /v1/tenants` — requires `tenants:write` (platform admin).
- `id` pattern: `^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$`. `201` created, `409` already exists.
- List: `GET /v1/tenants`. Tenants persist in Postgres across `docker compose down`.

The seeded `acme-eu` and `beta-us` tenants are created the same way (see
`deploy/local/keycloak/e2e.sh`).

## 5. Minting a token (for API/CLI calls)

**Tenant user** (`cf-console` client):

```bash
TOKEN=$(curl -s -X POST \
  http://localhost:8380/realms/cf/protocol/openid-connect/token \
  -d grant_type=password -d client_id=cf-console -d client_secret=cf-console-secret \
  -d username=acme-user -d password=acme123 -d scope=openid \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
```

**Platform admin** (`cf-admin` client) — as in §4. The tenant is derived from
the token's `cf_tenant` claim, so you usually should *not* also send
`X-CF-Tenant` (a mismatch is rejected).

## 6. Personal Access Tokens (PATs)

PATs are long-lived bearer tokens for machine callers (the ingestion worker, the
package seeder, MCP's control-plane client, CI). Format: `cfp_<random>`.

**Create** (needs `pats:write` — platform admin or a bound `tenant-admin`):

```bash
curl -s -X POST http://localhost:8080/v1/pats \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{
        "tenant_id": "platform",
        "subject": "ingestion-worker@local",
        "name": "ingest-bootstrap",
        "scopes": ["*"],
        "ttl_seconds": null
      }'
```

The response contains a `plaintext` field (e.g. `cfp_…`) **shown exactly once** —
store it now; only its SHA-256 hash is persisted.

| Method | Path | Notes |
|--------|------|-------|
| `POST` | `/v1/pats` | create; returns plaintext once |
| `GET` | `/v1/pats` | list metadata (`?tenant_id=` scoped) |
| `GET` | `/v1/pats/{id}` | metadata only |
| `POST` | `/v1/pats/{id}:revoke` | idempotent |

Use it like any bearer: `Authorization: Bearer cfp_…`.

### `CF_INGEST_CONTROL_TOKEN`

This env var is the PAT the ingestion worker / package seeder / MCP present to
the **keycloak-mode** control plane. In dev/header-trust mode it can be empty; in
keycloak mode an empty value causes `401` on those machine calls. Mint a
platform PAT (above), put it in `deploy/local/.env`, and restart the affected
services.

## 7. RBAC — granting a user access to a tenant

In **keycloak mode**, four roles are seeded at control-plane boot:

| role_id | permissions |
|---------|-------------|
| `platform-admin` | `*` |
| `tenant-admin` | `connectors:*`, `secrets:*`, `pats:*`, `runs:*`, `rbac:*` |
| `tenant-operator` | `connectors:read`, `connectors:execute`, `runs:*`, `secrets:read` |
| `tenant-auditor` | read-only + `audit:read` |

A brand-new tenant user has **no** binding, so write calls (e.g. creating a
secret ref or a connection) return `403` until a platform admin binds them.

**Bind a user to a role in a tenant** (`principal` is the JWT `sub` claim):

```bash
curl -s -X POST http://localhost:8080/v1/rbac/bindings \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{
        "tenant_id": "gamma-eu",
        "principal": "<user sub claim>",
        "role_id": "tenant-admin"
      }'
```

| Method | Path | Body |
|--------|------|------|
| `POST` | `/v1/rbac/roles` | `{id, description, permissions[]}` (custom roles) |
| `GET` | `/v1/rbac/roles` | — |
| `POST` | `/v1/rbac/bindings` | `{tenant_id, principal, role_id}` |
| `GET` | `/v1/rbac/bindings?tenant_id=` | list |

Platform operators (token `scope` contains `platform:admin`) bypass RBAC
entirely, which is why the seeded `platform-admin` can bootstrap everything.

## 8. First-time operator sequence (keycloak stack)

1. `./deploy/local/up.sh` — stack + Vault seed + packages + `dev` tenant.
2. Mint a **platform-admin** token (§5) → `POST /v1/tenants` for each real tenant
   (§4).
3. Create/confirm users in the IdP with the matching `cf_tenant` claim (§3).
4. `POST /v1/rbac/bindings` for any tenant user that needs write access (§7).
5. `POST /v1/pats` (platform scope) → put it in `.env` as
   `CF_INGEST_CONTROL_TOKEN`, restart the ingestion worker/seeder (§6).
6. **Create a connection** → [connections.md](./connections.md).

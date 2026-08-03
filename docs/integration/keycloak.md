# 1. Keycloak (authentication / OIDC)

Keycloak is the identity provider. When the platform runs in **keycloak mode**,
every `/v1/*` request must carry `Authorization: Bearer <JWT>`, and the token's
**`cf_tenant`** claim decides which tenant the caller acts in. This is the most
involved integration to repoint, because a replacement IdP must be *shaped* to
match a small contract (clients, client scopes, the tenant claim, and
audiences). This page tells you exactly what that contract is and how to satisfy
it on another Keycloak (or any OIDC-compliant IdP).

> Local reference realm: [`deploy/local/keycloak/realm-cf.json`](../../deploy/local/keycloak/realm-cf.json).
> Local wiring: [`deploy/local/keycloak/docker-compose.keycloak.yaml`](../../deploy/local/keycloak/docker-compose.keycloak.yaml).
> Auth modes and user creation basics: [`../deployment/users-and-auth.md`](../deployment/users-and-auth.md).

---

## 1.1 Who talks to Keycloak

| Component | How it uses Keycloak | Env prefix |
|-----------|----------------------|------------|
| `control-plane-api` | Verifies inbound JWTs (JWKS); brokers the console's auth-code exchange server-side via `/v1/auth/token`. | `CF_CONTROL_KEYCLOAK_*` |
| `northbound-mcp` | Verifies inbound JWTs for MCP `tools/*`; optionally enforces per-tool scopes. | `CF_MCP_KEYCLOAK_*` |
| `web-console` (browser SPA) | Runs the OIDC **authorization-code + PKCE** login against Keycloak; sends the resulting bearer to the control plane. | `VITE_OIDC_*` (build-time) |

Machine callers (`ingestion-worker`, `package-seeder`, the MCP→control-plane
bridge) do **not** use Keycloak — they present a **PAT** (`CF_INGEST_CONTROL_TOKEN`
etc.). See [users-and-auth.md](../deployment/users-and-auth.md#6-personal-access-tokens-pats).

---

## 1.2 The token contract (what every replacement IdP must emit)

A control-plane / MCP request is accepted only if the JWT satisfies **all** of:

| Requirement | Local value | Enforced by |
|-------------|-------------|-------------|
| Signed by the IdP, discoverable via JWKS | `…/realms/cf/protocol/openid-connect/certs` | `*_KEYCLOAK_JWKS_URI` |
| `iss` matches the configured issuer | `http://localhost:8380/realms/cf` | `*_KEYCLOAK_ISSUER` |
| `aud` contains the service audience | `cf-control` (API), `cf-mcp` (MCP) | `*_KEYCLOAK_AUDIENCE` |
| A tenant claim is present | `cf_tenant` (e.g. `acme-eu`) | `*_KEYCLOAK_TENANT_CLAIM` |
| `sub` identifies the principal | Keycloak user id | RBAC binding uses this |
| (admins only) `scope` contains `platform:admin` | added by the `cf-admin` client | control-plane authz |

So a replacement IdP must be able to (a) put a per-user **tenant** value into a
custom claim, (b) add the **audiences** `cf-control` and `cf-mcp`, and
(c) optionally mark platform operators with a `platform:admin` scope.

---

## 1.3 The issuer / JWKS split (read this before you change hosts)

The single most common Keycloak-in-a-network mistake:

- The **issuer** (`iss`) is baked into every token and must be identical for the
  browser and the backend, so it is set to the **public** URL clients reach
  (`http://localhost:8380/realms/cf` locally).
- Backend services usually **cannot** reach that public URL from inside the
  cluster/network, so they fetch **JWKS** over an **internal** address
  (`http://keycloak:8080/…/certs`).

That is why `*_KEYCLOAK_ISSUER` and `*_KEYCLOAK_JWKS_URI` are configured
**separately**. If you leave JWKS to be derived from the issuer, in-cluster
services try the public host and fail. When you move to another Keycloak, set
**issuer = the externally reachable URL** and **JWKS = whatever the service can
actually reach** (they may be the same if there's a single ingress).

---

## 1.4 The console token broker (`/v1/auth/token`)

The web console is a public SPA and must not hold a client secret. So the
control plane runs a **server-side broker**: the browser does the OIDC redirect,
receives an auth code, and posts it to `POST /v1/auth/token`; the control plane
exchanges it at Keycloak's token endpoint using the **confidential**
`cf-console` client secret and returns the tokens. This is why
`control-plane-api` is configured with `CF_CONTROL_KEYCLOAK_CLIENT_ID`,
`CF_CONTROL_KEYCLOAK_CLIENT_SECRET`, and `CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT`.

---

## 1.5 Full environment variable reference

### `control-plane-api` (`CF_CONTROL_*`)

| Variable | Local value | Meaning |
|----------|-------------|---------|
| `CF_CONTROL_AUTH_MODE` | `keycloak` | `dev` (header-trust) or `keycloak` (JWT). |
| `CF_CONTROL_KEYCLOAK_ISSUER` | `http://localhost:8380/realms/cf` | Expected `iss`; the public realm URL. |
| `CF_CONTROL_KEYCLOAK_JWKS_URI` | `http://keycloak:8080/realms/cf/protocol/openid-connect/certs` | Where the API fetches signing keys (internal). |
| `CF_CONTROL_KEYCLOAK_AUDIENCE` | `cf-control` | Required `aud`. |
| `CF_CONTROL_KEYCLOAK_TENANT_CLAIM` | `cf_tenant` | Claim read for the tenant. |
| `CF_CONTROL_KEYCLOAK_CLIENT_ID` | `cf-console` | Confidential client for the broker. |
| `CF_CONTROL_KEYCLOAK_CLIENT_SECRET` | `cf-console-secret` | Its secret (server-side only). |
| `CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT` | `http://keycloak:8080/realms/cf/protocol/openid-connect/token` | Where the broker exchanges the code. |

### `northbound-mcp` (`CF_MCP_*`)

| Variable | Local value | Meaning |
|----------|-------------|---------|
| `CF_MCP_AUTH_MODE` | `keycloak` | JWT verification on MCP. |
| `CF_MCP_KEYCLOAK_ISSUER` | `http://localhost:8380/realms/cf` | Expected `iss`. |
| `CF_MCP_KEYCLOAK_JWKS_URI` | `http://keycloak:8080/…/certs` | JWKS (internal). |
| `CF_MCP_KEYCLOAK_AUDIENCE` | `cf-mcp` | Required `aud`. |
| `CF_MCP_KEYCLOAK_TENANT_CLAIM` | `cf_tenant` | Tenant claim. |
| `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL` | `0` locally | `1` in production: require `mcp:call:<connector>__<cap>` scopes on `tools/call`. |
| `CF_MCP_CONTROL_TOKEN` | `${CF_INGEST_CONTROL_TOKEN}` | PAT the MCP bridge uses to call the (guarded) control plane. |

### `web-console` (`VITE_OIDC_*`, **build-time**)

Vite has no runtime env substitution — these are baked when the image is built,
so a change requires `docker compose build web-console` (or a rebuilt image).

| Build arg | Local value | Meaning |
|-----------|-------------|---------|
| `VITE_API_BASE_URL` | `http://localhost:8080` | Control-plane base URL the SPA calls. |
| `VITE_OIDC_AUTHORITY` | `http://localhost:8380/realms/cf` | OIDC issuer/authority (public). |
| `VITE_OIDC_CLIENT_ID` | `cf-console` | Public client the browser logs in with. |
| `VITE_OIDC_REDIRECT_URI` | `http://localhost:8091/auth/callback` | Must be a registered redirect URI on the client. |
| `VITE_OIDC_TENANT_CLAIM` | `cf_tenant` | Claim the SPA reads to lock the session's tenant. |

---

## 1.6 Pointing at another Keycloak — step by step

Follow this exactly; it reproduces the realm contract on a fresh Keycloak. The
example target is `https://id.example.com` with realm `cf`.

### Step 0 — decide URLs

- **Public issuer** (browser + `iss`): `https://id.example.com/realms/cf`.
- **Backend-reachable base** (JWKS/token): often the same behind one ingress,
  e.g. `https://id.example.com`. If the backends use an internal DNS name, use
  that for JWKS/token instead.

### Step 1 — create the realm

Import the shipped realm as a starting point and rename, or create `cf` fresh:

```bash
# Option A: import the reference realm, then edit hostnames/secrets in the UI
#   Realm settings → Partial import → upload deploy/local/keycloak/realm-cf.json
# Option B: create an empty realm named "cf" and build the pieces below.
```

Set **Realm settings → Tokens → Access token lifespan** to a sane value (local
is 900s).

### Step 2 — create the client scopes (this is the crux)

Create three client scopes with protocol mappers. These make tokens carry the
tenant and the right audiences.

1. **`cf-tenant-scope`** (assign as a **Default** scope to both clients):
   - Mapper **cf_tenant** — type *User Attribute*: user attribute `cf_tenant` →
     token claim `cf_tenant` (string), add to access token.
   - Mapper **cf-audience-control** — type *Audience*: included client audience
     `cf-control`, add to access token.
   - Mapper **cf-audience-mcp** — type *Audience*: included client audience
     `cf-mcp`, add to access token.
   - Mapper **subject** — the standard `sub` mapper (usually present).
2. **`platform:admin`** — a scope whose name is included in the token `scope`
   claim (set *Include in token scope* = on). Assign as **Default** scope to the
   **admin** client only. The control plane treats its presence as platform-admin.
3. **`profile`, `email`** — standard OIDC scopes (Keycloak ships these; the SPA
   requests `openid profile email`).

> If you use a non-Keycloak IdP: the equivalents are (a) a mapper from a user
> attribute/group to a `cf_tenant` claim, (b) audience configuration adding
> `cf-control` and `cf-mcp`, and (c) a way to add `platform:admin` to `scope`
> (or a separate group/role you translate). The claim name is configurable via
> `*_KEYCLOAK_TENANT_CLAIM`, so you can reuse an existing attribute if you prefer.

### Step 3 — create the clients

**`cf-console`** (tenant users + broker):
- Type: **confidential** (Client authentication ON), so it has a secret.
- Flows: **Standard flow** (auth code) + **Direct access grants** (password, for
  CLI/scripts) ON; Service accounts OFF.
- **Valid redirect URIs**: your console callback(s), e.g.
  `https://app.example.com/*` (and `http://localhost:5173/*` for dev).
- **Web origins**: your console origin(s).
- **Default client scopes**: `cf-tenant-scope`, `profile`, `email`.
- Copy the generated **secret** → this becomes `CF_CONTROL_KEYCLOAK_CLIENT_SECRET`.

**`cf-admin`** (platform operators):
- Same as above **plus** default scope `platform:admin`.
- Copy its secret if you use it for automation.

### Step 4 — create users with the tenant attribute

Every user needs a `cf_tenant` **user attribute** whose value is a control-plane
tenant id. Via the Admin API:

```bash
KC=https://id.example.com
ADMIN=$(curl -s -X POST "$KC/realms/master/protocol/openid-connect/token" \
  -d grant_type=password -d client_id=admin-cli \
  -d username=<kc-admin> -d password=<kc-admin-pass> \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s -X POST "$KC/admin/realms/cf/users" \
  -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' \
  -d '{
        "username":"acme-user","enabled":true,
        "email":"user@acme.example","emailVerified":true,
        "attributes":{"cf_tenant":["acme-eu"]},
        "credentials":[{"type":"password","value":"<pw>","temporary":false}]
      }'
```

> The `cf_tenant` value here must match a tenant you create in the control plane
> (`POST /v1/tenants`). The claim does not create the tenant row — see
> [users-and-auth.md](../deployment/users-and-auth.md#4-creating-a-tenant).

### Step 5 — point the services at the new Keycloak

Set the env for `control-plane-api` and `northbound-mcp` (compose override,
k8s ConfigMap/Secret, or `.env`):

```bash
# control-plane-api
CF_CONTROL_AUTH_MODE=keycloak
CF_CONTROL_KEYCLOAK_ISSUER=https://id.example.com/realms/cf
CF_CONTROL_KEYCLOAK_JWKS_URI=https://id.example.com/realms/cf/protocol/openid-connect/certs
CF_CONTROL_KEYCLOAK_AUDIENCE=cf-control
CF_CONTROL_KEYCLOAK_TENANT_CLAIM=cf_tenant
CF_CONTROL_KEYCLOAK_CLIENT_ID=cf-console
CF_CONTROL_KEYCLOAK_CLIENT_SECRET=<cf-console secret from Step 3>
CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT=https://id.example.com/realms/cf/protocol/openid-connect/token

# northbound-mcp
CF_MCP_AUTH_MODE=keycloak
CF_MCP_KEYCLOAK_ISSUER=https://id.example.com/realms/cf
CF_MCP_KEYCLOAK_JWKS_URI=https://id.example.com/realms/cf/protocol/openid-connect/certs
CF_MCP_KEYCLOAK_AUDIENCE=cf-mcp
CF_MCP_KEYCLOAK_TENANT_CLAIM=cf_tenant
CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=1     # production: require per-tool scopes
```

### Step 6 — rebuild the console (mandatory)

Because the OIDC config is baked at build time, changing the IdP requires a
rebuild with the new build args:

```bash
docker compose build web-console \
  --build-arg VITE_API_BASE_URL=https://api.example.com \
  --build-arg VITE_OIDC_AUTHORITY=https://id.example.com/realms/cf \
  --build-arg VITE_OIDC_CLIENT_ID=cf-console \
  --build-arg VITE_OIDC_REDIRECT_URI=https://app.example.com/auth/callback \
  --build-arg VITE_OIDC_TENANT_CLAIM=cf_tenant
```

(In k8s, set these as image build args in CI and deploy the new tag.)

### Step 7 — restart and verify

```bash
# restart the affected services
docker compose up -d control-plane-api northbound-mcp web-console

# 1) can you mint a tenant token?
TOKEN=$(curl -s -X POST \
  https://id.example.com/realms/cf/protocol/openid-connect/token \
  -d grant_type=password -d client_id=cf-console -d client_secret=<secret> \
  -d username=acme-user -d password=<pw> -d scope=openid \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# 2) decode it — confirm iss, aud (cf-control + cf-mcp), and cf_tenant
python3 -c 'import base64,json,sys;p=sys.argv[1].split(".")[1];print(json.dumps(json.loads(base64.urlsafe_b64decode(p+"=="*(-len(p)%4))),indent=2))' "$TOKEN"

# 3) call an authenticated endpoint
curl -s -H "Authorization: Bearer $TOKEN" https://api.example.com/v1/connectors
```

You should see `iss` = your issuer, `aud` containing `cf-control` (and `cf-mcp`),
and `cf_tenant` = `acme-eu`. Step 3 should return `200`, not `401`.

---

## 1.7 Migration checklist

- [ ] Realm `cf` exists on the new IdP.
- [ ] `cf-tenant-scope` emits the `cf_tenant` claim and the `cf-control` + `cf-mcp` audiences.
- [ ] `platform:admin` scope exists and is default on the admin client.
- [ ] `cf-console` (confidential) has correct redirect URIs + web origins; secret copied.
- [ ] `cf-admin` created if you need platform operations.
- [ ] Users carry a `cf_tenant` attribute matching control-plane tenants.
- [ ] `CF_CONTROL_KEYCLOAK_*` and `CF_MCP_KEYCLOAK_*` set (issuer public, JWKS reachable).
- [ ] Console rebuilt with new `VITE_OIDC_*`.
- [ ] Token decodes with correct `iss`/`aud`/`cf_tenant`; a `/v1/*` call returns `200`.
- [ ] Machine PATs re-minted against the (now keycloak-mode) control plane if the issuer/DB changed.

---

## 1.8 Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| `401 invalid issuer` | `iss` in the token ≠ `*_KEYCLOAK_ISSUER`. Align the public URL; remember the console's `VITE_OIDC_AUTHORITY` must match too. |
| `401` + JWKS/connection errors in logs | `*_KEYCLOAK_JWKS_URI` not reachable from the container. Use the internal address, not the public one. |
| `401 invalid audience` | The client's token doesn't carry `cf-control`/`cf-mcp`. Add the audience mappers to `cf-tenant-scope`. |
| Authenticated but `tenant` is empty/wrong | User missing the `cf_tenant` attribute, or `*_KEYCLOAK_TENANT_CLAIM` mismatch. |
| Console login loops / redirect error | Redirect URI not registered on `cf-console`, or the console was not rebuilt after changing `VITE_OIDC_*`. |
| `403` after a successful login | Auth works but the user has no RBAC binding — see [users-and-auth.md](../deployment/users-and-auth.md#7-rbac--granting-a-user-access-to-a-tenant). |
| Everything works but MCP `tools/call` is denied | `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=1` and the token lacks `mcp:call:*` scopes. Mint scoped tokens or relax for non-prod. |
| Machine callers `401` | They present a PAT, not a JWT — mint a fresh platform PAT and set `CF_INGEST_CONTROL_TOKEN`. |

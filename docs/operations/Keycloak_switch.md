# Switching Keycloak — from our `cf` realm to an external product's IdP

**Purpose:** Move the stack's identity provider from the **Keycloak we run
today** (local `cf` realm at `http://localhost:8380`) to **another
product's existing Keycloak**, with the smallest possible blast radius. The
design goal from `docs/architecture/connection_handler.md` is that "run on `cxn_…`" and
"which Keycloak" are independent — so this switch is **config-first**, with
a short list of code items to finish.

**Version:** 0.1 · **Date:** 2026-07-22 · **Status:** Design → runbook

**Read first:** `docs/architecture/connection_handler.md` (the `cxn_…` PCID contract),
`docs/architecture/auth_pcid_like_flow.md` (§2 token claims, §10/§11 current-state +
checklist). This doc is the "flip the IdP" companion to those.

---

## 0. TL;DR

> The switch is **three token claims and one equality**:
> `iss` must match, `aud` must be ours, and `cf_tenant == tenants.id`.
> Everything downstream (`cxn_…`, tenant isolation, Vault brokerage) is
> unchanged — it never knew *which* Keycloak minted the token.

| What changes | What does NOT change |
|---|---|
| Issuer / JWKS / audience / client + `cf_tenant` mapper point at *their* realm | The `cf-auth` verifier code, `cxn_…` resolution, RBAC, Vault brokerage |
| Tenant provisioning (their tenant → our `tenants` row) | The connection instances + handles themselves |
| Console OIDC authority + token-broker client | The console UI (tenant-lock already shipped) |

---

## 1. Why it's config-first

The verifier (`libs/cf-auth` → `KeycloakOIDCVerifier`) is realm-agnostic:
it fetches + caches JWKS from whatever issuer it's told, checks
`iss`/`aud`/`exp`, and reads the tenant from a configurable claim. So
pointing at a different Keycloak is *settings*, not a rewrite. The only
contract their realm must honour:

| Claim | Must be | Why |
|---|---|---|
| `iss` | their realm issuer (matches our configured issuer) | signature + issuer check |
| `aud` | `cf-mcp` (MCP edge) and/or `cf-control` (REST) | "token is for us" |
| `cf_tenant` | **exactly** our `tenants.id` (e.g. `acme-eu`) | the isolation key — no lookup table |
| `scope` | `mcp:call:<connector>__<capability>` (or `mcp:call:*`) | capability authorization |
| `sub` | stable subject | audit + RBAC bindings |

**The one equality that makes it work:** the value their Keycloak mapper
emits on `cf_tenant` must equal the `id` we store via `POST /v1/tenants`.

---

## 2. Current wiring (our `cf` realm) — the baseline you're moving off

From `deploy/local/keycloak/docker-compose.keycloak.yaml`:

| Setting | Value today |
|---|---|
| `CF_CONTROL_KEYCLOAK_ISSUER` | `http://localhost:8380/realms/cf` |
| `CF_CONTROL_KEYCLOAK_JWKS_URI` | `http://keycloak:8080/realms/cf/protocol/openid-connect/certs` |
| `CF_CONTROL_KEYCLOAK_AUDIENCE` | `cf-control` |
| `CF_CONTROL_KEYCLOAK_TENANT_CLAIM` | `cf_tenant` |
| `CF_CONTROL_KEYCLOAK_CLIENT_ID` / `_SECRET` | `cf-console` / `cf-console-secret` |
| `CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT` | `http://keycloak:8080/realms/cf/protocol/openid-connect/token` |
| `CF_MCP_KEYCLOAK_ISSUER` | `http://localhost:8380/realms/cf` |
| `CF_MCP_KEYCLOAK_JWKS_URI` | `http://keycloak:8080/realms/cf/protocol/openid-connect/certs` |
| `CF_MCP_KEYCLOAK_AUDIENCE` | `cf-mcp` |
| `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL` | `0` (demo — relaxed) |
| `VITE_OIDC_AUTHORITY` (web-console, build arg) | `http://localhost:8380/realms/cf` |
| `VITE_OIDC_CLIENT_ID` | `cf-console` |

> **Gotcha to carry over:** the issuer/JWKS split. `iss` is pinned to the
> *browser-reachable* host URL; in-cluster services fetch JWKS via an
> internal address. When switching, preserve this split for their realm
> (public issuer for `iss` match, backchannel JWKS URI for the containers).

---

## 3. Target wiring (their realm) — same keys, new values

Create an override (e.g. `deploy/local/keycloak/docker-compose.extkc.yaml`)
or set these in the target environment. Same env keys, their values:

```yaml
services:
  control-plane-api:
    environment:
      CF_CONTROL_AUTH_MODE: "keycloak"
      CF_CONTROL_KEYCLOAK_ISSUER: "https://<their-kc>/realms/<their-realm>"
      CF_CONTROL_KEYCLOAK_JWKS_URI: "https://<their-kc>/realms/<their-realm>/protocol/openid-connect/certs"
      CF_CONTROL_KEYCLOAK_AUDIENCE: "cf-control"
      CF_CONTROL_KEYCLOAK_TENANT_CLAIM: "cf_tenant"   # or their chosen claim name
      # Console SSO broker (only if they use our console):
      CF_CONTROL_KEYCLOAK_CLIENT_ID: "cf-console"
      CF_CONTROL_KEYCLOAK_CLIENT_SECRET: "<confidential-secret>"
      CF_CONTROL_KEYCLOAK_TOKEN_ENDPOINT: "https://<their-kc>/realms/<their-realm>/protocol/openid-connect/token"

  northbound-mcp:
    environment:
      CF_MCP_AUTH_MODE: "keycloak"
      CF_MCP_KEYCLOAK_ISSUER: "https://<their-kc>/realms/<their-realm>"
      CF_MCP_KEYCLOAK_JWKS_URI: "https://<their-kc>/realms/<their-realm>/protocol/openid-connect/certs"
      CF_MCP_KEYCLOAK_AUDIENCE: "cf-mcp"
      # Production: require per-tool scopes (undo the demo relaxation).
      CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL: "1"

  web-console:
    build:
      args:
        VITE_OIDC_AUTHORITY: "https://<their-kc>/realms/<their-realm>"
        VITE_OIDC_CLIENT_ID: "cf-console"       # or their public SPA client
        VITE_OIDC_REDIRECT_URI: "https://<our-console-host>/auth/callback"
        VITE_OIDC_TENANT_CLAIM: "cf_tenant"
```

If the tenant-claim name differs on their side, set
`*_KEYCLOAK_TENANT_CLAIM` to match — the code reads whatever you name.

---

## 4. What *they* must configure (their Keycloak)

- **A client per audience we expose.** `cf-mcp` (agents → MCP) and, if they
  drive our REST/console, `cf-control`. Each token must carry the matching
  `aud`.
- **A protocol mapper** that emits `cf_tenant = <our tenant id>` on the
  access token (hardcoded per group/tenant, or derived from a user
  attribute). This is the load-bearing mapping.
- **Per-tenant client scopes** granting `mcp:call:<connector>__<capability>`
  (or `mcp:call:*` for an admin agent). Required once we set
  `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=1` in production.
- **Service accounts** for machine agents (client-credentials grant) if they
  call us headless.

---

## 5. Tenant provisioning — mirror their tenant into ours

Their Keycloak owns the tenant; our control plane needs a mirror `tenants`
row so connections/runs/secrets can attach. Pick one (**decision D1**):

| Option | How | Trade-off |
|---|---|---|
| **Webhook / CLI (recommended)** | They call `POST /v1/tenants {id:<cf_tenant>}` right after creating the Keycloak tenant | Explicit, auditable, ordering-safe |
| **Lazy auto-provision** | On first verified request for an authenticated-but-unknown tenant, create the mirror row (behind a feature flag) | Zero orchestration on their side; must guard against typo'd claims minting junk tenants |

Either way, **the string must match**: `cf_tenant` claim == `tenants.id`
(pattern `^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$`).

Then bind their subject(s) to a role so RBAC authorizes them:
`POST /v1/rbac/bindings` (e.g. `tenant-admin` for a client who manages
connections; `tenant-operator` for run-only agents).

---

## 6. Code items to finish before a production switch

These are the non-config remainders (also tracked in
`auth_pcid_like_flow.md` "what's still pending"):

- **S1 · Derived-principal forwarding.** `routers/proxy.py` currently
  forwards the inbound `Authorization` header verbatim to satellites. For a
  clean trust boundary, forward a *derived* `X-CF-Principal` (+ tenant)
  instead. Required if satellites shouldn't see their raw token.
- **S2 · Internal callers under keycloak mode.** With header-trust off, the
  package-seeder and the MCP→control-plane bridge must present a bearer
  (the bridge already uses `CF_MCP_CONTROL_TOKEN` = a platform PAT; confirm
  the seeder path). Issue platform PATs (`POST /v1/pats`) for any internal
  service that talks to the guarded control plane.
- **S3 · Restore the scope gate.** Set
  `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=1` and ensure their tokens carry the
  `mcp:call:*` scopes (relaxed to `0` only for our local demo).
- **S4 · Live-IdP verification.** Add an integration test against their
  Keycloak: JWKS rotation, `aud` rejection, missing-`cf_tenant` rejection,
  `403 tenant_mismatch` on a spoofed `X-Tenant-Id`.

---

## 7. Switch procedure (runbook)

Do this in a staging environment first; it's reversible (§8).

1. **Pre-flight (their side).** Client(s) `cf-mcp`/`cf-control` exist, the
   `cf_tenant` mapper emits the right ids, per-tenant scopes assigned.
2. **Mirror tenants.** For each tenant, ensure `POST /v1/tenants {id}` (or
   enable lazy auto-provision). Re-create RBAC bindings for their subjects.
3. **Finish code items** S1–S3 as needed (S3 mandatory for production).
4. **Apply target wiring** (§3). Bring up `control-plane-api` and
   `northbound-mcp` with the new issuer/aud/JWKS. **Rebuild `web-console`**
   with the new `VITE_OIDC_*` build args (Vite bakes them at build time).
5. **Smoke test** (§9). Mint a token from *their* realm and run the checks.
6. **Cut over** the console DNS / redirect URI to their login.
7. **Turn on** `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=1` once their tokens
   carry scopes.

---

## 8. Rollback

The switch is fully reversible because it's config:

- Re-apply the `cf`-realm override
  (`deploy/local/keycloak/docker-compose.keycloak.yaml`) and rebuild the
  console with the `localhost:8380` `VITE_OIDC_*` args.
- Nothing in Postgres/Vault changes on a switch — connections, handles, and
  secrets are IdP-agnostic — so rollback is just pointing back.
- Keep both overrides side by side during the transition; a bad JWKS URL or
  `aud` mismatch fails *closed* (401/403), so a broken switch can't leak.

---

## 9. Verification checklist

Run against the target IdP after §7:

- [ ] `GET /healthz` on both edges is green.
- [ ] A token from *their* realm (`aud=cf-mcp`, `cf_tenant=acme-eu`) calls an
      MCP tool with a `cxn_…` handle and succeeds.
- [ ] A token from *their* realm (`aud=cf-control`) drives a REST
      `:execute` (by UUID today, by `cxn_…` after `connection_handler.md`
      workstream H).
- [ ] A token **missing `cf_tenant`** is rejected.
- [ ] A token with the **wrong `aud`** is rejected.
- [ ] A **spoofed `X-Tenant-Id`** that disagrees with `cf_tenant` → `403
      tenant_mismatch`.
- [ ] A `cxn_…` handle from **another tenant** → `CONNECTION_NOT_FOUND`.
- [ ] Console login redirects to *their* Keycloak; the session is
      tenant-locked to `cf_tenant`; the switcher is hidden for non-admins.
- [ ] Audit rows record the resolved connection handle + instance id.

---

## 10. What is explicitly out of scope

- **Postgres RLS backstop** — API-layer tenant scoping only (per
  `auth_pcid_like_flow.md`).
- **Embedded / white-label console (Model B)** and **headless (Model C)** —
  the tenant-locked shared console (Model A) is what ships; B/C are later.
- **Multi-IdP at once** — this doc covers a *switch*, not federating several
  external Keycloaks simultaneously (would need a per-issuer verifier map).

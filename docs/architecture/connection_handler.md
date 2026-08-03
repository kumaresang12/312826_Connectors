# Connection Handler (`cxn_…`) — our PCID, on our existing Keycloak

**Purpose:** Make the **Connection Handle** (`cxn_…`) the first-class,
PCID-style identity that *every* caller — an AI agent, a backend service,
or our console — uses to run our connectors, **on the Keycloak we already
run today** (the local `cf` realm at `http://localhost:8380`). It answers:

1. Are we really doing "PCID-like"? → **Yes.** Our `cxn_…` handle is the
   direct analogue of Pinkfish's **PCID** (PinkConnect ID). This doc makes
   that the load-bearing contract.
2. What do we need to **implement** so the whole application can be driven
   by `cxn_…` end-to-end — using our current Keycloak, no new IdP required?

> **Scope note.** This doc is deliberately about our **existing** Keycloak.
> Switching the IdP to *another product's* Keycloak later is a config-first
> exercise handled in a companion doc: **`docs/operations/Keycloak_switch.md`**. The
> whole point of the design below is that "run on `cxn_…`" and "which
> Keycloak" are independent — nail the handle now, swap the IdP later.

**Version:** 0.2 · **Date:** 2026-07-22 · **Status:** Design → build plan

**Companion docs (read first — this doc extends, never weakens them):**
- `docs/connectors/connector_discovery.md` — the Connection Handle (PCID) design, the
  §2.4 selection rules, and the §5 security invariants.
- `docs/architecture/auth_pcid_like_flow.md` — the Keycloak↔framework auth model + the
  current-state matrix.
- `docs/operations/Keycloak_switch.md` — **later**: point the stack at an external
  product's Keycloak (config-first).
- `docs/architecture/security-model.md` · `docs/architecture/mcp-tool-plane.md`.

---

## 0. TL;DR — the contract

> **The token proves _who + which tenant_. The `cxn_…` handle picks _which
> account_. Credentials are always brokered server-side from Vault — never
> in the token, never in the handle.**

| Pinkfish | Ours |
|---|---|
| **PCID** passed in tool args | **Connection Handle** `cxn_…` passed in tool args |
| PinkConnect stores OAuth creds | Control-plane connection instance + `vault://` refs |
| MCP Farm proxies to vendor | `northbound-mcp` → control-plane `:execute` → runtime |

The handle is a deterministic, opaque, tenant-scoped pointer:

```
cxn_<base32(connection_instance_uuid)>     e.g. cxn_epw4si5u2naxdephcja7ahkj6y
```

See `to_handle()` in `services/control-plane-api/src/control_plane_api/handles.py`.

---

## 1. Where identity comes from today (our `cf` realm)

Our stack already runs Keycloak in `keycloak` mode. The local `cf` realm
plays the **identity provider** role — it mints the JWTs our auth edge
verifies. This is intentionally the *same shape* an external IdP would
take, which is exactly why swapping it later (`Keycloak_switch.md`) is
config-only.

```mermaid
flowchart LR
  subgraph IDP["Our Keycloak — cf realm (localhost:8380)"]
    KC["users + tenants<br/>client: cf-console"]
  end
  subgraph OURS["Our framework"]
    EDGE["Auth edge<br/>northbound-mcp + control-plane middleware<br/>(cf-auth verifier)"]
    CP["control-plane-api<br/>tenants, connections (cxn_…), runs"]
    RW["runtime + ingestion workers"]
    V["Vault (credentials)"]
  end
  KC -->|"OIDC JWT (sub, cf_tenant, scopes)"| EDGE
  EDGE -->|"verify → VerifiedPrincipal(tenant, subject, scopes)"| EDGE
  EDGE -->|"resolve cxn_… within tenant → instance UUID"| CP
  CP -->|"RunRequest(tenant, secret_refs)"| RW
  RW -->|"resolve vault:// → short-lived creds"| V
```

Current wiring (already live — no change needed to start the handle work):

| Service | Key settings (today) |
|---|---|
| `control-plane-api` | `CF_CONTROL_AUTH_MODE=keycloak`, issuer `…/realms/cf`, `aud=cf-control`, tenant-claim `cf_tenant`, `/v1/auth/token` broker via `cf-console` |
| `northbound-mcp` | `CF_MCP_AUTH_MODE=keycloak`, issuer `…/realms/cf`, `aud=cf-mcp`, tenant-claim `cf_tenant` (scope gate relaxed for demo: `CF_MCP_REQUIRE_SCOPE_FOR_TOOLS_CALL=0`) |
| `web-console` | `VITE_OIDC_AUTHORITY=…/realms/cf`, client `cf-console`, tenant-claim `cf_tenant` |

From the edge inward, **everything is keyed by `tenant_id`** (never by
user). `VerifiedPrincipal` (`libs/cf-auth`) is the one shape the token
resolves into: `(tenant, subject, scopes)`.

---

## 2. What the Connection Handle is (recap)

| Property | Behaviour |
|---|---|
| **Deterministic** | `cxn_ = base32(instance_uuid).lower()` — same instance → same handle forever. No reverse index needed to *derive* it. |
| **Opaque** | Agents must not parse it; it's just a pointer. |
| **Stable** | Backed by the durable Postgres instance UUID. |
| **No secrets** | Encodes only the instance id — never credentials, never the tenant. |
| **Tenant-scoped at resolution** | The handle doesn't *encode* tenant; resolution only searches the caller's tenant, so a foreign handle simply doesn't resolve → `CONNECTION_NOT_FOUND` (no existence oracle). |

The three ids not to confuse:

| Concept | Example | Used where |
|---|---|---|
| **Instance id** (UUID) | `23edc923-…` | Control-plane CRUD + `:execute`, handle derivation |
| **Connection name** | `acme-s3-accenture` | Human label / dev alias |
| **Connection handle (PCID)** | `cxn_epw4si5u2naxdephcja7ahkj6y` | The `connection` arg a caller passes |

---

## 3. Current state — what already works vs. the gaps

Grounded in today's code, running on our `cf` realm.

| Capability | State | Where |
|---|---|---|
| Handle **derivation** (`cxn_ = base32(uuid)`) | ✅ | `control_plane_api/handles.py` (`to_handle`, `is_handle`) |
| Handle **surfaced** on `GET /v1/connectors` + `:execute` response | ✅ | `schemas.py` computed `handle`; `routers/connectors.py` |
| **MCP resolution**: strip `connection` arg → resolve within tenant → forward to `{uuid}:execute` | ✅ | `northbound_mcp/control_plane_dispatch.py` |
| **Selection rules** (§2.4: present / single default / ambiguous → `ConnectionHandleRequired` / not-found → `ConnectionNotFound`) | ✅ | `control_plane_dispatch.py` |
| **Discovery** (`capabilities_discover`, `capability_details`) | ✅ | `northbound_mcp/sidekick.py` |
| Auth on our `cf` realm (JWT verify, `cf_tenant`, `ScopedTenantDep`, RBAC, PAT, `/v1/auth/token`) | ✅ live | `libs/cf-auth`, control-plane, MCP |
| **REST `:execute` accepts a `cxn_` handle** | ❌ **gap** — path keys on the raw instance UUID only; no `from_handle` decoder exists | `routers/connectors.py` `{instance_id}:execute` |
| **Per-tenant handle `enum` in `tools/list`** | ⚠️ verify | `northbound-mcp` |
| **Console shows `cxn_…`** (copy) + Expose-via-MCP toggle | ⚠️ partial | `web-console` |
| Audit records the resolved handle | ⚠️ verify | control-plane + MCP audit |

**Bottom line:** the PCID mechanism is *already implemented on the MCP
lane and runs on our current Keycloak*. To "drive the whole application by
`cxn_…`" we mainly need to make `cxn_…` first-class on the **REST** lane and
finish the console/discovery ergonomics. **No IdP change is required to do
any of this.**

---

## 4. End-to-end target flow (our Keycloak + `cxn_…`)

```mermaid
sequenceDiagram
    autonumber
    participant AG as Agent / service / console
    participant KC as Our Keycloak (cf realm)
    participant MCP as northbound-mcp (edge)
    participant CP as control-plane-api
    participant RW as runtime/ingestion
    participant V as Vault

    AG->>KC: login / service account → JWT (aud, cf_tenant=acme-eu, scopes)
    AG->>MCP: tools/call {name, connection: cxn_…} + Bearer
    MCP->>MCP: verify JWT → principal(tenant=acme-eu); scope check; strip connection
    MCP->>CP: resolve cxn_… within acme-eu → instance UUID
    MCP->>CP: POST /v1/connectors/{uuid}:execute
    CP->>RW: RunRequest(tenant, secret_refs)
    RW->>V: resolve vault:// → short-lived creds (e.g. STS)
    RW-->>AG: result (via run poll)
```

The REST lane converges on the same run — once `cxn_…` is accepted there
(workstream H below).

---

## 5. What we need to implement (on our existing Keycloak)

Two workstreams. Nothing here touches the IdP — that's `Keycloak_switch.md`.

### H — Make `cxn_…` first-class on the REST lane (not just MCP)

Today MCP resolves the handle then calls `{uuid}:execute`; a REST caller
must already know the UUID. To let *any* module drive us purely by handle:

- **H1 · `from_handle()` decoder.** Add the inverse of `to_handle` in
  `handles.py` (base32-decode → UUID; validate round-trip). Deterministic,
  no storage. Unit-test `from_handle(to_handle(u)) == u`.
- **H2 · Accept `cxn_…` wherever `{instance_id}` is accepted.** In
  `routers/connectors.py`, normalise the path param: if `is_handle(id)`,
  decode via `from_handle` **and** re-assert the resolved instance's tenant
  == caller tenant (so a decoded-but-foreign handle still 404s). Applies to
  `:execute`, `:validate`, `:plan`, `:discover`, `GET`, `PATCH`, `DELETE`.
- **H3 · (alternative) resolve endpoint.**
  `GET /v1/connectors:resolve?handle=cxn_…` → `{instance_id}` (tenant-
  scoped). Decision D2 below — H2 gives the cleanest "everything is `cxn_`".
- **H4 · Ingestion trigger by handle.** Allow an optional `connection:
  cxn_…` on `POST /v1/ingestion/trigger` so a specific instance can be
  targeted (tenant-validated) rather than "all connections for the connector".

### C — `cxn_…` ergonomics & governance (close the PCID loop)

- **C1 · Per-tenant handle `enum` in `tools/list`.** Advertise the valid
  `cxn_…` values for the caller's tenant on each tool's `inputSchema`
  (design §2.5) so agents self-discover accounts. Computed per-request.
- **C2 · Whitelist-first exposure.** Keep "a connection is MCP-callable only
  after it's exposed" — surface an **Expose via MCP** toggle on the console
  Connections page and honour the `CF_MCP_*_CONNECTIONS` seed list.
- **C3 · Console handle surfacing.** Show `cxn_…` with copy-to-clipboard on
  the Connections list + detail (like Pinkfish shows the PCID).
- **C4 · Handle lifecycle.** Issued implicitly on create; stable for life;
  **invalidated on delete** (resolution 404s). Document the no-rotation
  stance (rotate = new connection = new handle); if rotation is ever needed,
  add an alias table rather than changing the derivation.
- **C5 · Audit carries the handle.** Ensure `mcp.tool.invoked` (and the REST
  run audit) record the resolved `handle` + instance id so the console shows
  *which account* was used. (`:execute` already returns `handle`; confirm it
  lands in audit `detail`.)

---

## 6. Security invariants (non-negotiable — from `connector_discovery.md` §5)

1. **Tenant binding.** A handle resolves only within the caller's tenant
   (from verified `cf_tenant`). Cross-tenant → `CONNECTION_NOT_FOUND`. This
   must hold on the **REST** lane too once H2/H3 land — decode is not
   enough; re-assert tenant.
2. **No credentials in the handle.** It's a pointer; creds stay in Vault,
   brokered per run. Anti-passthrough (`_strip_passthrough_tokens`) still
   runs — an agent can't smuggle its token in as a secret ref.
3. **Scope is orthogonal.** `mcp:call:<connector>__<capability>` authorises
   the capability; the handle only selects the account. **Both** must pass.
4. **Whitelist-first.** A handle for an unexposed connection isn't callable
   even if it resolves; discovery never surfaces it.
5. **Audit.** Every invocation records the resolved handle + instance id.

---

## 7. Decisions to confirm before building

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D2 | `cxn_…` on REST (H2 vs H3) | normalise path param **or** resolve endpoint | H2 — "everything is a handle" is the cleaner PCID story; keep H3 as an internal helper |
| D3 | Dev name-alias | keep name-as-handle in dev only | Keep (ergonomic); production callers must use opaque `cxn_…` |
| D5 | Handle rotation | none vs alias table | None for v1; revisit only if a compliance need appears |

(IdP-switch decisions — external tenant sync, audience split, etc. — live in
`docs/operations/Keycloak_switch.md`.)

---

## 8. Phased build plan (existing Keycloak)

| Phase | Deliverable | Acceptance |
|---|---|---|
| **P0** | This doc + decisions D2/D3/D5 signed off | — |
| **P1 (H1–H2)** | `from_handle` + `cxn_…` accepted on REST `:execute` (tenant-checked) | `POST /v1/connectors/cxn_…:execute` runs against our `cf`-realm token; foreign `cxn_…` → 404; UUID path still works |
| **P2 (C1–C3)** | `tools/list` handle `enum`; console handle + Expose-via-MCP | Operator exposes a 2nd connection; both handles appear for that tenant only |
| **P3 (H4, C4–C5)** | Ingestion-by-handle; lifecycle on delete; audit carries handle | Trigger ingestion for one `cxn_…`; audit shows the account; deleted handle 404s |
| **Later** | **Switch IdP** to an external product's Keycloak | see `docs/operations/Keycloak_switch.md` |

P1 delivers "drive the app by `cxn_…`" on the Keycloak we already run.

---

## 9. Quick reference — calling by handle (on our `cf` realm)

```bash
# 1. Mint a token from OUR Keycloak (cf realm, cf-console client)
TOKEN=$(curl -s -X POST \
  "http://localhost:8380/realms/cf/protocol/openid-connect/token" \
  -d grant_type=password -d client_id=cf-console -d client_secret=cf-console-secret \
  -d username=acme-user -d password=acme123 -d "scope=openid cf-tenant-scope" \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

# 2a. MCP lane (works today)
curl -X POST http://localhost:8084/mcp -H "Authorization: Bearer $TOKEN" \
  -d '{"jsonrpc":"2.0","id":"1","method":"tools/call",
       "params":{"name":"aws-s3__list_objects",
                 "arguments":{"connection":"cxn_epw4si5u2naxdephcja7ahkj6y","max_keys":10}}}'

# 2b. REST lane (after H1–H2) — drive the app purely by the handle
curl -X POST "http://localhost:8080/v1/connectors/cxn_epw4si5u2naxdephcja7ahkj6y:execute" \
  -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
  -d '{"capability":"list_objects","input":{"max_keys":10}}'
```

Both paths converge on the same governed run: verify token → resolve handle
within tenant → `{uuid}:execute` → runtime → Vault-brokered short-lived
creds.

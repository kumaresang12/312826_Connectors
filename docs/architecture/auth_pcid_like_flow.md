# PCID-like Auth & Connection Flow (Keycloak orchestrator → our connectors)

**Purpose:** Explain how an **external orchestrator** — one that already
registers users and creates tenants in **Keycloak** — plugs into this
connector framework. It answers two questions:

1. *"They create connections against our existing catalogue and use them —
   how does that work for us?"*
2. *"How does the PCID-type authentication work for us?"*
3. *"How do we give different clients access to the UI to create
   connections?"* (§12)

The short answer: **they own identity, we own connections + credential
brokerage + execution.** Their Keycloak token proves *who* the caller is
and *which tenant*; our **Connection Handle** (`cxn_…`, our PCID) selects
*which connection* a tool runs against; and credentials are always
brokered server-side from Vault — never carried in the token or the handle.

**Version:** 1.1 · **Date:** 2026-07-20 · **Status:** Design + current-state

> **Changelog v1.1** — The 4-phase auth & tenant-isolation roadmap has
> landed on `control-plane-api`. Native JWT verification, tenant
> auto-scoping, RBAC enforcement, the `/v1/auth/token` broker, PAT
> verification, and the console tenant-lock / login guard are all
> **implemented** (dev mode stays permissive; `keycloak` mode is opt-in
> via env). §10 and §12 below are updated to reflect this; the remaining
> gaps are now deployment/config and a few explicitly-deferred items
> (see §10 "What's still pending").

**Companion docs:**
- `docs/connectors/connector_discovery.md` — the Connection Handle (PCID) design + §2.4
  selection rules + §5 invariants. This doc applies that design to a
  Keycloak-fronted orchestrator.
- `docs/architecture/security-model.md` — tenant isolation, Vault path convention, SVID.
- `docs/architecture/mcp-tool-plane.md` — MCP scope grammar + anti-passthrough.

---

## 0. TL;DR — the division of responsibility

| Concern | Owned by **their orchestrator** (Keycloak) | Owned by **us** (this framework) |
|---|---|---|
| **Users** | Register/authenticate users in a Keycloak realm | — (we never store users) |
| **Tenants** | Create the tenant (realm/group/client mapper) | Mirror it as a `tenants` row (`POST /v1/tenants`) |
| **Token** | Mint OIDC JWT with `cf_tenant` claim + `mcp:call:*` scopes | Verify it (`libs/cf-auth` on `northbound-mcp`) |
| **Catalogue** | — | Publish connector packages (`GET /v1/packages`) |
| **Connection** | User picks a connector + supplies config | Store instance (durable), split secrets → `vault://`, mint **Connection Handle** |
| **PCID / handle** | Pass `connection: cxn_…` in tool args | Resolve handle → instance, tenant-checked |
| **Credentials** | Never sees them | Broker short-lived creds from Vault, per run |

The **PCID equivalent** here is the **Connection Handle** (`cxn_…`): an
opaque, deterministic, tenant-scoped pointer to one connection instance.
It is the exact analogue of Pinkfish's PCID — see
`docs/connectors/connector_discovery.md`.

---

## 1. Mental model: two identity domains, one boundary

There are **two** identity systems and they meet at exactly one place.

```mermaid
flowchart LR
  subgraph ORCH["Their orchestrator (identity domain)"]
    KC["Keycloak realm<br/>users + tenants"]
    USR["User / agent"]
  end
  subgraph OURS["Our framework (resource domain)"]
    EDGE["Auth edge<br/>(northbound-mcp / gateway)"]
    CP["control-plane-api<br/>tenants, connections, runs"]
    RW["runtime + ingestion<br/>workers"]
    V["Vault<br/>(credentials)"]
  end
  USR -->|"login"| KC
  KC -->|"OIDC JWT<br/>(sub, cf_tenant, scopes)"| USR
  USR -->|"MCP tools/call + Bearer JWT"| EDGE
  EDGE -->|"verify JWT → VerifiedPrincipal<br/>(tenant, scopes)"| EDGE
  EDGE -->|"X-CF-Principal / tenant"| CP
  CP -->|"RunRequest (tenant, secret_refs)"| RW
  RW -->|"resolve vault:// per run"| V
```

**The boundary is the auth edge.** Their Keycloak token is verified there,
turned into a `VerifiedPrincipal(tenant, subject, scopes)`, and from that
point inward everything is keyed by **tenant id** — not by user. We never
persist their users; we only persist tenants, connections, and runs, each
stamped with `tenant_id`.

`VerifiedPrincipal` is the internal shape we resolve the token into:

```16:30:libs/cf-auth/src/cf_auth/principal.py
class VerifiedPrincipal(BaseModel):
    """A caller whose token has been verified.
    ...
        tenant: The tenant this principal is acting for. Resolved from
            the token's ``cf_tenant`` claim (Keycloak client mapper) or
            from a per-realm mapping table for tenants that share a
            realm.
        subject: The ``sub`` claim — stable per-user or per-service
            identifier issued by the IdP.
        scopes: The parsed ``scope`` claim as a frozenset.
    """
```

---

## 2. What Keycloak must put in the token

For us to verify a caller and route them to the right tenant, the
orchestrator's Keycloak client needs **three** things on the access token:

| Claim | Example | Why we need it |
|---|---|---|
| `iss` | `https://kc.acme.com/realms/acme` | Must match our configured `issuer` |
| `aud` | `cf-mcp` (our client id) | Token must be *for us* |
| `cf_tenant` | `acme-eu` | Maps the caller to **our** tenant row |
| `scope` | `mcp:call:aws-s3__* openid` | Authorizes *which capabilities* they can call |
| `sub` | `f81d…` | Stable subject for audit |

The tenant claim name is configurable (`keycloak_tenant_claim`, default
`cf_tenant`). Add a Keycloak **client mapper** that writes the tenant id
onto that claim. Our verifier requires it and rejects tokens without it:

```272:283:libs/cf-auth/src/cf_auth/verifier.py
        tenant = claims.get(self._realm.tenant_claim)
        if not isinstance(tenant, str) or not tenant:
            raise InvalidTokenError(
                f"token is missing tenant claim {self._realm.tenant_claim!r}"
            )
```

The verifier itself is Keycloak-native (fetches + caches JWKS, checks
`iss`/`aud`/`exp`, extracts scopes):

```145:156:libs/cf-auth/src/cf_auth/verifier.py
class KeycloakOIDCVerifier:
    """OAuth 2.1 resource server verifier backed by Keycloak.

    Instances are cheap and safe to share across requests. The JWKS is
    fetched on first use and cached for ``jwks_cache_seconds``; a
    signature-verification failure invalidates the cache so a rotated
    key is picked up on the next call.
```

Turn it on with settings on `northbound-mcp`:

```41:49:services/northbound-mcp/src/northbound_mcp/settings.py
    auth_mode: Literal["dev", "keycloak"] = "dev"
    require_scope_for_tools_call: bool = True

    # Keycloak realm — only consulted when auth_mode == "keycloak".
    keycloak_issuer: str = ""
    keycloak_audience: str = ""
    keycloak_tenant_claim: str = "cf_tenant"
    keycloak_jwks_uri: str = ""  # empty => derive from issuer
    keycloak_leeway_seconds: int = 60
```

So `CF_MCP_AUTH_MODE=keycloak`, `CF_MCP_KEYCLOAK_ISSUER=…`,
`CF_MCP_KEYCLOAK_AUDIENCE=cf-mcp` wires their realm to us.

---

## 3. Scopes — how "they can use it" is authorized

A Keycloak token grants **capabilities**, not connections. The scope
grammar is `mcp:call:<connector>__<capability>` (wildcards allowed). At
`tools/call` time we check the principal's scopes against the tool:

```78:96:services/northbound-mcp/src/northbound_mcp/auth.py
def scope_for_tool(tool_name: str) -> str:
    return f"mcp:call:{tool_name}"

def principal_can_call(
    principal: VerifiedPrincipal, tool_name: str, *, connector: str
) -> bool:
    ...
    candidates = {
        f"mcp:call:{connector}__{capability}",
        f"mcp:call:{connector}.{capability}",
        f"mcp:call:{connector}__*",
        "mcp:call:*",
    }
    return bool(principal.scopes & candidates)
```

Example Keycloak client-scope assignments per tenant:

| The tenant should… | Grant scope |
|---|---|
| Search + read any S3 connection | `mcp:call:aws-s3__*` |
| Only read GitHub issues | `mcp:call:github__list_issues` |
| Everything (admin agent) | `mcp:call:*` |

**Scope is orthogonal to the handle.** The scope says *what capability*;
the handle says *which account*. Both must pass. (Invariant §5.3 in
`docs/connectors/connector_discovery.md`.)

---

## 4. Tenant provisioning — Keycloak tenant ↔ our tenant

When the orchestrator creates a tenant in Keycloak, it must also create a
**mirror tenant row** in our control plane so connections/runs/secrets can
be attached to it. This is a single API call:

```17:33:services/control-plane-api/src/control_plane_api/routers/tenants.py
@router.post(
    "",
    response_model=TenantOut,
    status_code=status.HTTP_201_CREATED,
    responses=CREATE_RESPONSES,
)
async def create_tenant(
    body: TenantCreate,
    repo: RepoDep,
    actor: IdentityDep,
) -> TenantRecord:
    record = TenantRecord(id=body.id, display_name=body.display_name)
```

**Contract:** the `cf_tenant` claim value the Keycloak mapper emits **must
equal** the `id` you pass to `POST /v1/tenants` (pattern
`^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$`). That equality is the whole
tenant-mapping mechanism — no separate lookup table needed.

```
Keycloak tenant "acme-eu"  ──(cf_tenant claim)──►  tenants.id = "acme-eu"
```

Everything downstream carries `tenant_id`, so this one string is the
isolation key across connections, secrets, runs, and Vault paths
(`kv/data/tenants/{tenant}/…`).

---

## 5. Connection creation against our catalogue

### 5.1 The catalogue the user picks from

The orchestrator's UI (or ours) lists the published connectors:

- `GET /v1/packages` — connector packages in the catalogue
- `GET /v1/packages/{name}/versions/{version}` — includes a flattened
  `config_schema` (field names, types, **which fields are secrets**,
  `auth_profile`), so the "create connection" form knows what to collect.

### 5.2 Creating the connection

The user submits config to `POST /v1/connectors`. We validate the tenant
and that the package version is published, then persist a **durable**
instance:

```92:120:services/control-plane-api/src/control_plane_api/routers/connectors.py
    if await repo.get_tenant(body.tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="tenant not found")
    if await repo.get_version(body.package_name, body.package_version) is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(
                f"package {body.package_name}=={body.package_version} not found; "
                "publish it first via /v1/packages"
            ),
        )
```

Secrets are separated from plain config automatically — anything that
looks like `vault://…` is treated as a secret reference, everything else
is plain config:

```333:349:services/control-plane-api/src/control_plane_api/routers/connectors.py
def _partition_secret_refs(
    config: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Split ``config`` into (non-secret values, ``vault://`` secret refs.
    ...
    """
    config_values: dict[str, Any] = {}
    secret_refs: dict[str, str] = {}
    for key, value in config.items():
        if isinstance(value, str) and value.startswith("vault://"):
            secret_refs[key] = value
        else:
            config_values[key] = value
    return config_values, secret_refs
```

So a create body looks like:

```json
{
  "tenant_id": "acme-eu",
  "name": "aws-s3-prod",
  "package_name": "aws-s3",
  "package_version": "1.4.0",
  "default_capability": "list_objects",
  "config": {
    "bucket": "acme-prod-docs",
    "region": "eu-west-1",
    "role_arn": "arn:aws:iam::123:role/cf-read",
    "access_key_id": "vault://kv/data/tenants/acme-eu/connectors/aws-s3/aws-s3-prod#access_key_id",
    "secret_access_key": "vault://kv/data/tenants/acme-eu/connectors/aws-s3/aws-s3-prod#secret_access_key"
  }
}
```

The instance id is a UUID primary key in Postgres — durable and stable
across restarts, which is what makes the handle stable:

```255:266:services/control-plane-api/src/control_plane_api/db/models.py
class ConnectorInstanceRow(Base):
    __tablename__ = "connector_instances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_connector_instance_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
```

---

## 6. The PCID: our Connection Handle (`cxn_…`)

### 6.1 What it is and how it's derived

Every connection instance gets a **Connection Handle** — a deterministic,
opaque base32 encoding of its durable instance id. This is our PCID:

```32:39:services/control-plane-api/src/control_plane_api/handles.py
def to_handle(instance_id: str) -> str:
    """Return the stable Connection Handle for a connection instance id."""
    try:
        raw = uuid.UUID(instance_id).bytes
    except (ValueError, AttributeError, TypeError):
        raw = str(instance_id).encode("utf-8")
    encoded = base64.b32encode(raw).decode("ascii").rstrip("=").lower()
    return f"{HANDLE_PREFIX}{encoded}"
```

It is surfaced (computed, not stored) on every `GET /v1/connectors`
response:

```322:328:services/control-plane-api/src/control_plane_api/schemas.py
    @computed_field  # type: ignore[prop-decorator]
    @property
    def handle(self) -> str:
        """Stable, tenant-scoped Connection Handle (our PCID; see
        docs/connectors/connector_discovery.md §2). Derived from the durable instance
        id so agents can select *which* connection a tool runs against.
        """
        return to_handle(self.id)
```

| Property | Behavior |
|---|---|
| **Deterministic** | Same instance → same `cxn_…` forever |
| **Opaque** | Agents must not parse it; it's just a pointer |
| **Stable** | Backed by durable Postgres UUID |
| **No secrets** | Encodes only the instance id — never credentials |
| **Tenant-scoped at resolution** | The handle doesn't *encode* tenant; resolution only searches the caller's tenant, so a foreign handle simply doesn't resolve |

### 6.2 The three IDs (don't confuse them)

| Concept | Example | Used where |
|---|---|---|
| **Instance id** (UUID) | `550e8400-e29b-…` | Control-plane CRUD, `:execute`, handle derivation |
| **Connection name** | `aws-s3-prod` | Runtime routing key (`connection_id`) |
| **Connection handle (PCID)** | `cxn_kufu…` | The `connection` arg an agent passes in MCP |

### 6.3 The non-negotiable invariants (from `connector_discovery.md` §5)

1. **Tenant binding** — a handle resolves only within the caller's tenant
   (from the Keycloak `cf_tenant` claim). Cross-tenant → `CONNECTION_NOT_FOUND`
   (no existence oracle).
2. **No credentials in handle** — it's a pointer; creds live in Vault and
   are brokered per run. The agent never sees `vault://` or a resolved secret.
3. **Scope is orthogonal** — capability comes from `mcp:call:*` scope; the
   handle only selects the account. Both must pass.
4. **Whitelist-first** — a connection that isn't MCP-exposed isn't callable
   even if the handle resolves.
5. **Audit** — every invocation records the resolved handle + instance id.

---

## 7. Using a connection: how the PCID resolves at call time

When the agent calls a tool with `connection: cxn_…`, `northbound-mcp`:

1. verifies the Keycloak JWT → `VerifiedPrincipal(tenant, scopes)`
2. checks the `mcp:call:*` scope for the tool
3. **strips** the `connection` arg (it never reaches the connector)
4. lists connections **for that tenant only** and resolves the handle
5. forwards to control-plane `:execute` using the resolved **instance UUID**

Strip + tenant-scoped listing:

```95:107:services/northbound-mcp/src/northbound_mcp/control_plane_dispatch.py
        connection_arg = request.input.get("connection")
        forward_input = {k: v for k, v in request.input.items() if k != "connection"}
        ...
            instances = await self._list_instances(
                client, tenant=request.tenant, connector=request.connector,
                principal=principal,
            )
```

Selection (§2.4 rules — explicit handle, or single default, or "handle
required" error when ambiguous):

```187:216:services/northbound-mcp/src/northbound_mcp/control_plane_dispatch.py
        if connection_arg is not None:
            inst = by_handle.get(connection_arg) or by_name.get(connection_arg)
            if inst is None:
                return None, DispatchResult(
                    ...
                    error_type="ConnectionNotFound",
                    ...
                )
            return inst, None
        ...
        if len(exposed) > 1:
            ...
            return None, DispatchResult(
                ...
                error_type="ConnectionHandleRequired",
                error_message=(
                    "multiple connections are exposed for connector "
                    f"{request.connector!r}; pass a 'connection' handle. "
                    f"Valid handles: {handles}"
                ),
            )
        return exposed[0], None
```

---

## 8. Credentials are never passed through — they're brokered

This is the crux of "PCID-type" auth: the caller's token proves *identity*,
but it is **never** the credential used against S3/GitHub/etc. Those are
brokered server-side from Vault, per run.

**Anti-passthrough** is enforced at the MCP edge — an agent cannot smuggle
its Keycloak token into a connector call disguised as a secret:

```136:150:services/northbound-mcp/src/northbound_mcp/app.py
def _strip_passthrough_tokens(
    secret_refs: dict[str, str], *, inbound_bearer: str | None
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Return ``(clean_refs, stripped_keys)``.
    ...
    Rationale: the MCP layer is the anti-token-passthrough boundary. An
    agent must never smuggle its Keycloak-issued token into a downstream
    connector call disguised as a secret ref. Downstream credentials are
    always broker-minted (Phase 10).
    """
```

At run time the worker resolves `vault://` refs and, for cloud connectors,
mints **short-lived** credentials (e.g. S3 `sts:AssumeRole`):

```418:436:libs/cf-auth/src/cf_auth/vault_broker.py
    async def _mint_sts(self, request: MintRequest) -> BrokeredCredential:
        mount, role = parse_engine_uri(request.ref.uri)
        ...
        payload = await asyncio.to_thread(
            self._aws_sts, mount, role, ttl, token
        )
```

So the chain is: **Keycloak token → tenant → connection instance →
`vault://` ref → short-lived credential**. The user/agent sees none of the
last three.

---

## 9. End-to-end: a new tenant, from Keycloak to a working call

```mermaid
sequenceDiagram
    autonumber
    participant ORCH as Orchestrator
    participant KC as Keycloak
    participant CP as control-plane-api
    participant AG as User/Agent
    participant MCP as northbound-mcp
    participant RW as runtime worker
    participant V as Vault

    Note over ORCH,CP: Provisioning (once per tenant)
    ORCH->>KC: create realm/group + cf_tenant mapper (acme-eu)
    ORCH->>CP: POST /v1/tenants {id:"acme-eu"}
    ORCH->>CP: POST /v1/connectors (pick catalogue pkg + config)
    CP-->>ORCH: instance {id, handle: cxn_…}
    ORCH->>V: write vault://…/aws-s3-prod (secrets)

    Note over AG,RW: Runtime (per call)
    AG->>KC: login → JWT (cf_tenant, mcp:call:aws-s3__*)
    AG->>MCP: tools/call {connection: cxn_…} + Bearer
    MCP->>MCP: verify JWT → principal(tenant=acme-eu)
    MCP->>MCP: scope check + strip connection arg
    MCP->>CP: resolve handle (tenant-scoped) → instance UUID
    MCP->>CP: POST /v1/connectors/{uuid}:execute
    CP->>RW: RunRequest(tenant, secret_refs)
    RW->>V: resolve vault:// (mint short-lived creds)
    RW-->>AG: result (via run poll)
```

**Bulk / ingestion path** works the same for tenancy and credentials, but
is operator/workflow-driven (Temporal) rather than agent-driven: it
discovers active connections per tenant from `GET /v1/connectors` and
resolves the same `vault://` refs at execute time. There is no MCP scope
gate on ingestion because there's no interactive agent — tenant isolation
comes from which connections were registered into the worker.

---

## 10. Current state vs. what the orchestrator must build

As of **v1.1**, the 4-phase auth/tenant-isolation roadmap has landed, so
the control-plane now speaks Keycloak natively (opt-in) alongside the MCP
plane. The table below is the honest state; everything previously marked
⚠️ is now ✅ in code — what remains is deployment/config plus a few
explicitly-deferred items (see "What's still pending").

| Capability | Status today | Action for the integration |
|---|---|---|
| **Keycloak JWT verification (MCP)** | ✅ Implemented (`libs/cf-auth` + `northbound-mcp`, `auth_mode=keycloak`) | Configure issuer/audience/tenant-claim; add Keycloak client + mapper |
| **`cf_tenant` claim → tenant** | ✅ Verifier requires it | Add Keycloak **client mapper** emitting `cf_tenant` = our tenant id |
| **`mcp:call:*` scope enforcement** | ✅ Enforced on `tools/call` | Assign per-tenant client scopes in Keycloak |
| **Connection Handle (PCID)** | ✅ Deterministic, tenant-scoped, exposed on `GET /v1/connectors` | Store/pass the `handle` from create response |
| **Credential brokerage / anti-passthrough** | ✅ Vault broker + MCP strip + executor scrub | Write secrets to the `vault://` paths; set `role_arn` for STS |
| **Tenant mirror row** | ✅ `POST /v1/tenants` | Orchestrator calls it right after Keycloak tenant create |
| **Control-plane API JWT verification** | ✅ **Implemented** (Phase 1). In-process auth middleware verifies the Keycloak JWT → `VerifiedPrincipal` and stashes it on `request.state`; `caller_identity` prefers the verified subject over the raw header. Dev mode stays permissive | Set `CF_CONTROL_AUTH_MODE=keycloak` + issuer/audience/tenant-claim. No separate gateway required |
| **Auto tenant-scoping on list endpoints** | ✅ **Implemented** (Phase 2). `ScopedTenantDep` forces non-admins to `principal.tenant`; `?tenant_id=` is honored only for platform admins | Nothing — enforced server-side |
| **Console SSO token exchange (`/v1/auth/token`)** | ✅ **Implemented** (Phase 4). Server-side auth-code (+PKCE) exchange; client secret stays server-side; refresh token is not forwarded to the browser | Set `CF_CONTROL_KEYCLOAK_CLIENT_ID`/`_SECRET` (+ token endpoint or derive from issuer) |
| **PAT verification** | ✅ **Implemented** (Phase 4). `Authorization: Bearer cfp_…` is hashed and resolved against the PAT store (expiry/revocation/tenant checks) into a `VerifiedPrincipal` | Issue PATs via `POST /v1/pats`; machine callers present them directly |
| **RBAC enforcement** | ✅ **Implemented** (Phase 2). `require_permission(...)` loads the principal's bindings + roles (wildcard-aware) and gates mutations; default roles seeded in keycloak mode | Bind subjects to roles via `POST /v1/rbac/bindings` |

The control-plane trust model today (verified principal preferred over the
spoofable header):

```92:108:services/control-plane-api/src/control_plane_api/deps.py
def caller_identity(
    request: Request,
    x_cf_principal: Annotated[str | None, Header(alias="X-CF-Principal")] = None,
) -> str:
    """Extract the caller's identity for audit/actor fields.

    Prefers the *verified* principal resolved by the auth middleware
    (`request.state.principal`, Phase 1) over the raw ``X-CF-Principal``
    header, so the recorded actor cannot be spoofed once ``auth_mode`` is
    ``keycloak``. Falls back to the header (then ``anonymous``) on the
    rare paths the middleware skips.
    """

    principal = get_principal(request)
    if principal is not None:
        return principal.subject
    return x_cf_principal or "anonymous"
```

**Takeaway:** both the *agent/MCP* path **and** the *management* path
(control-plane CRUD) now speak Keycloak end-to-end. The "gateway" from the
original design is realized as **in-process auth middleware** in
`control-plane-api` (reusing `cf-auth`), so no separate nginx/Envoy hop is
required. Dev mode (`auth_mode=dev`, the default) remains the safety valve
that keeps the local stack and tests working with no token.

### What's still pending

Code-wise the roadmap is complete; these are the true remainders:

- **Real Keycloak deployment + config** (the §11 checklist): stand up /
  point at a realm, add the `cf_tenant` client mapper, and flip
  `CF_CONTROL_AUTH_MODE=keycloak` (+ issuer/audience/client-id/secret).
  Our code ships in `dev` mode by default. **Orchestrator-side.**
- **End-to-end verification against a live Keycloak.** Current tests use
  hermetic fakes / mock-transport; no run against an actual IdP yet.
- **`proxy.py` principal forwarding.** The reverse-proxy router still
  forwards `Authorization` verbatim to satellites; forwarding a *derived*
  principal instead is a deliberate follow-up, not yet done.
- **Postgres RLS backstop** — explicitly out of scope (API-layer scoping
  only).
- **Console UI polish for external clients** — the tenant-lock, login
  guard, and query-key isolation are in (§12), but the *embedded /
  white-label* (Model B) and *headless* (Model C) options remain future
  work.

---

## 11. Integration checklist for the orchestrator

**One-time platform setup**
- [ ] Register a Keycloak client for us (`aud = cf-mcp`) and add a
      protocol mapper that emits `cf_tenant`.
- [ ] Set `CF_MCP_AUTH_MODE=keycloak` + issuer/audience/tenant-claim on
      `northbound-mcp`.
- [ ] Set `CF_CONTROL_AUTH_MODE=keycloak` + issuer/audience/tenant-claim on
      `control-plane-api` (native JWT verification is in-process now — no
      separate gateway needed). Add `CF_CONTROL_KEYCLOAK_CLIENT_ID`/`_SECRET`
      if you use the `/v1/auth/token` broker for our console login.
- [ ] Publish the connector catalogue (`POST /v1/packages` → lifecycle
      `PUBLISHED`).

**Per tenant**
- [ ] Create the Keycloak tenant (realm/group) with `cf_tenant = <id>`.
- [ ] `POST /v1/tenants {id: <id>}` (same string).
- [ ] Assign `mcp:call:*` client scopes for the connectors they may use.

**Per connection**
- [ ] Write credentials to `vault://kv/data/tenants/{tenant}/connectors/{connector}/{name}#field`.
- [ ] `POST /v1/connectors` with config (secrets as `vault://` refs).
- [ ] Keep the returned `handle` (`cxn_…`) — that's the PCID the agent passes.

**Per call (agent)**
- [ ] Get a Keycloak token (login or service account).
- [ ] `tools/call` with `Authorization: Bearer <jwt>` and
      `connection: cxn_…` when the tenant has more than one connection for
      that connector.

---

## 12. Console access for clients (the UI)

The question this section answers: *"How do we give different clients
access to the UI so they can create connections?"*

### 12.1 The console is already multi-tenant

We ship **one** web-console deployment that serves all tenants. It already
has the moving parts:

- a **tenant switcher** in the top bar that lists `GET /v1/tenants`,
- an `X-Tenant-Id` header attached to **every** API call
  (`web-console/src/lib/api/client.ts`),
- a 4-step **create-connection wizard** at `/connections/new` that posts to
  `POST /v1/connectors` (pick catalogue package → config JSON with
  `vault://` refs → save → validate/discover).

So "can one console serve many clients" is already **yes**. The real design
choice is the *access model* — because the console was built for **internal
operators** (a free tenant dropdown that shows every tenant, and no
enforced login), which is wrong to expose to an external client as-is.

### 12.2 Chosen model: **A — Shared SSO console, tenant-locked by the token**

We use the **same single console**, and each client signs in through their
**Keycloak** (brokered into ours). The `cf_tenant` claim on the token
**locks** the session to exactly one tenant; the tenant switcher is hidden
for external clients. This reuses everything already built (connections,
secrets, runs, DLP) with the least effort.

```mermaid
flowchart LR
  subgraph CLIENT["Client user"]
    U["Browser"]
  end
  subgraph KC["Keycloak (their realm)"]
    LOGIN["OIDC login"]
  end
  subgraph OURS["Our side"]
    GW["Gateway<br/>(verify JWT →<br/>X-CF-Principal + tenant)"]
    UI["web-console<br/>(tenant-locked)"]
    CP["control-plane-api"]
  end
  U -->|"1. no session → redirect"| LOGIN
  LOGIN -->|"2. JWT (cf_tenant=acme-eu)"| U
  U -->|"3. app + Bearer JWT"| UI
  UI -->|"4. /v1/* + Bearer"| GW
  GW -->|"5. X-CF-Principal + X-Tenant-Id=acme-eu"| CP
```

**Why A (vs. embedded / headless):**

| Model | What it is | We chose… |
|---|---|---|
| **A. Shared SSO console (tenant-locked)** | One console; SSO; `cf_tenant` claim pins the tenant; switcher hidden | ✅ **Yes** — reuses the whole console, least effort |
| B. Embedded / white-label | Model A embedded/branded inside the client's portal | Later — a thin skin on top of A |
| C. Headless | Client builds its own UI on our API (`/v1/packages`, `/v1/connectors`) | Only if a client wants to own the UX |

Model B is intentionally a **superset of A**: once A is in place, embedding
(iframe/subdomain + branding) is additive, not a rewrite.

### 12.3 What "tenant-locked" means concretely

For an **external client** session, the console must **not** behave like the
operator console:

| Behavior | Operator console (dev mode) | Client console (Model A) | Status |
|---|---|---|---|
| Active tenant | First of `GET /v1/tenants`, free switcher | **Pinned to `cf_tenant` claim** from the session | ✅ Shipped |
| Tenant switcher | Visible, lists all tenants | **Hidden** (only shown for platform/admin roles) | ✅ Shipped |
| Login | Not enforced (dev) | **Enforced** — `/login` initiator (PKCE) + root guard + 401/403 redirect | ✅ Shipped |
| `"dev"` fallback tenant | Used when OIDC not configured | **Removed** when OIDC is configured | ✅ Shipped |
| Query-cache isolation | n/a | Active tenant folded into React Query keys | ✅ Shipped |

These behaviors switch on automatically once OIDC is configured
(`VITE_OIDC_*`); with OIDC unset the console keeps its permissive operator
behavior for local dev.

Everything else in the wizard (`/connections/new`) works unchanged — the
client picks a published connector from the catalogue, fills config, and the
secrets go in as `vault://` refs exactly as in §5.

### 12.4 The load-bearing part is the auth middleware, not the UI

The UI changes above are mostly **cosmetic/UX**. Real tenant isolation does
**not** come from the browser — it comes from the **control-plane auth
middleware** (Phase 1/2), which realizes the "gateway" role in-process. In
`keycloak` mode it:

1. verifies the client's Keycloak JWT (`cf-auth` verifier),
2. derives the tenant from the `cf_tenant` claim,
3. ignores a spoofed browser identity — the verified `VerifiedPrincipal`
   is authoritative, and a mismatched `X-Tenant-Id` header is rejected
   with `403 tenant_mismatch`,
4. auto-scopes every list endpoint to the caller's tenant (`ScopedTenantDep`)
   and gates mutations by RBAC (`require_permission`).

So tenant-locking is enforced server-side, not honor-system. (In `dev`
mode these checks are permissive by design so the local stack keeps
working.)

### 12.5 Onboarding a new client (Model A)

1. **Platform admin** creates the tenant: Keycloak tenant (realm/group with
   `cf_tenant=<id>` mapper) + `POST /v1/tenants {id:<id>}` (same string).
2. **RBAC:** bind the client's subject(s) to that tenant (`/rbac` →
   `POST /v1/rbac/bindings`) so the gateway/API authorizes them.
3. **Client user** opens the console → redirected to their Keycloak login →
   returns with a JWT whose `cf_tenant` pins the session.
4. **Client** goes to `/connections/new`, picks a catalogue connector, fills
   config (secrets as `vault://` refs), and saves → `POST /v1/connectors`.
5. The connection gets its stable **handle** (`cxn_…`); the client's agents
   then use it per §6–§8.

### 12.6 Console changes required for Model A (status)

Independent of A/B/C, these had to land before external clients touch the
UI. **All shipped** as part of the auth roadmap (Phases 1–4):

- [x] **JWT verification + tenant injection** — realized as in-process auth
      middleware in `control-plane-api` (verifies the JWT, makes the
      verified principal authoritative, auto-scopes + RBAC-gates). No
      separate gateway (§10, §12.4).
- [x] **Tenant from claim**, not `tenants[0]`/`"dev"`
      (`tenant-switcher.tsx`, `connections_.new.tsx`, `lib/auth/session.ts`).
- [x] **Hide the switcher** for non-admin (single-tenant) sessions
      (`components/tenant-switcher.tsx`).
- [x] **Login initiator + route guard** — `/login` (PKCE) initiator, root
      `beforeLoad` guard, and a global `ApiError.isAuth` → `/login` redirect
      (`routes/login.tsx`, `routes/__root.tsx`, `router.tsx`); the callback
      at `routes/auth.callback.tsx` handles the return leg.
- [x] **Tenant in React Query keys** so a switch/relogin can't serve another
      tenant's cached data (`lib/api/hooks.ts`).
- [x] **Remove the `"dev"` fallback** when OIDC is configured.

**Still open (future, not blocking Model A):**

- [ ] **Model B (embedded / white-label)** — iframe/subdomain + branding on
      top of the now-shipped Model A.
- [ ] **Model C (headless)** — for clients who want to own the UX on our API.
- [ ] **Live end-to-end run against a real Keycloak** (current tests are
      hermetic; see §10 "What's still pending").

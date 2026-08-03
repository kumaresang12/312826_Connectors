# Connector Discovery & Connection Handles (our "PCID")

**Purpose:** Give agents a Pinkfish-style way to (a) **select which
connection** a connector tool runs against at call time — our equivalent
of Pinkfish's **PCID** — and (b) **discover** the right tool + connection
from a natural-language description, without hard-coding tool names. This
is the design we build against; nothing here changes the security model,
it extends the MCP surface we already ship.

**Version:** 1.0 · **Date:** 2026-07-17 · **Status:** Design (pre-build)

**Companion docs:**
- `docs/architecture/mcp-tool-plane.md` — MCP invariants (scope grammar, anti-passthrough,
  resource URIs). This doc **must not** violate those.
- `docs/planning/top_priority.md` — connector build set + ingestion lanes.
- `docs/architecture/security-model.md` — tenant isolation, Vault brokerage.

---

## 0. TL;DR

| Pinkfish | Ours (this doc) |
|---|---|
| **PCID** (PinkConnect ID) passed in tool args | **Connection Handle** (`cxn_…`) passed in tool args |
| PinkConnect stores OAuth creds | Control-plane connection instance + Vault `vault://` refs |
| `capabilities_discover` on `pinkfish-sidekick` | `capabilities_discover` on our embedded **`cf-sidekick`** server |
| `capability_details` | `capability_details` |
| MCP Farm proxies to vendor | `northbound-mcp` bridges → control-plane `:execute` → runtime |

Two additions, both backward-compatible:

1. **Connection Handle** — an opaque, tenant-scoped id that resolves
   server-side to exactly one connection instance. Lets **one connector
   expose many connections** (accounts / regions / environments) through
   MCP; the agent picks one by handle. The agent never sees credentials.
2. **`cf-sidekick`** — an embedded (no-connection) MCP server exposing
   `capabilities_discover` + `capability_details` so an agent can find
   the right `(tool, handle)` from a plain-English task.

---

## 1. Why we need this

Today the MCP dispatcher binds a **single** connection per
`(tenant, connector)` at seed time:

```python
# services/northbound-mcp/src/northbound_mcp/composition.py (today)
connection_names[(settings.s3_tenant, "aws-s3")] = settings.s3_connection  # one only
```

That is fine for a single demo connection, but it cannot express the
common real case:

- `aws-s3` with `aws-s3-prod`, `aws-s3-eu`, `aws-s3-dr` (three buckets/roles).
- `github` with `github-public` **and** `github-acme` (a PAT-backed org).

Pinkfish solves the identical problem with the **PCID**: the tool is
generic (`gmail_search_emails`), and the **PCID argument** says *which
account*. We adopt the same shape with a **Connection Handle**.

And discovery: agents shouldn't need to memorize `aws-s3__list_objects`.
Pinkfish's `capabilities_discover` turns *"list files dropped in our
ingest bucket"* into the right tool + PCID. We mirror that with
`cf-sidekick`.

---

## 2. Connection Handle (the PCID equivalent)

### 2.1 What it is

An opaque, stable, **tenant-scoped** identifier for one connection
instance. It carries **no secrets** — it is a *pointer* the server
resolves to the connection's stored config + `vault://` secret refs.

```
cxn_<base32(connection_instance_id)>        e.g. cxn_k7q2f8x3m1a9
```

- **Opaque** — agents treat it as a bearer-free handle; they never parse it.
- **Stable** — survives restarts (it derives from the durable connection
  instance id, which is Postgres-backed as of B.M5).
- **Tenant-scoped** — a handle only resolves inside the tenant that owns
  the connection. Cross-tenant use is denied (see §5).
- **Aliasable in dev** — for local ergonomics the connection **name**
  (`aws-s3-demo`) is accepted anywhere a handle is, when — and only when —
  the caller's tenant owns exactly one connection by that name. Production
  agents should use the opaque handle.

> **Naming.** We call it a *Connection Handle*; the wire argument key is
> `connection`. "CID" / "handle" are used interchangeably in code.

### 2.2 Where it comes from

Nothing new to store — a handle is a deterministic encoding of the
existing connection instance id. The control-plane simply **surfaces** it:

- `GET /v1/connectors` (instance list) gains a `handle` field.
- The console Connections page shows the handle (copy-to-clipboard),
  exactly like Pinkfish shows the PCID on a connection.

### 2.3 How it's passed at call time

The handle rides in the tool **arguments** (Pinkfish-identical):

```bash
curl -X POST http://localhost:8084/mcp \
  -H 'X-CF-Tenant: dev' -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":"1","method":"tools/call",
       "params":{"name":"aws-s3__list_objects",
                 "arguments":{"connection":"cxn_k7q2f8x3m1a9","max_keys":10}}}'
```

Resolution (in `ControlPlaneBridgeDispatcher`):

1. Extract `connection` from `arguments` (strip it before forwarding to
   the connector — it is routing metadata, not connector input).
2. Resolve `connection` → connection instance, **asserting the instance's
   tenant == caller tenant**.
3. Confirm the instance's `package_name == <connector>` from the tool name.
4. Forward to `POST /v1/connectors/{instance_id}:execute` as today.

### 2.4 Selection rules (backward-compatible)

For a given `(tenant, connector)` the server knows the set of
MCP-exposed connections (see §4):

| Case | Behaviour |
|---|---|
| `connection` arg **present** | Resolve it; run against that instance. |
| absent **and** exactly one exposed connection | Use it (today's behaviour — nothing breaks). |
| absent **and** >1 exposed connections | Refuse with `CONNECTION_HANDLE_REQUIRED`, listing the valid handles in the error `data`. |
| handle not found / wrong tenant / wrong connector | `CONNECTION_NOT_FOUND` (never reveals another tenant's handle). |

### 2.5 Advertising handles in `tools/list`

Each tool's `inputSchema` gains an optional `connection` property whose
`enum`/`examples` are the handles valid **for the caller's tenant**:

```json
{
  "name": "aws-s3__list_objects",
  "inputSchema": {
    "type": "object",
    "properties": {
      "connection": {
        "type": "string",
        "description": "Connection handle (which account/bucket to use).",
        "enum": ["cxn_k7q2f8x3m1a9", "cxn_9m1a3x8f2q7k"]
      },
      "max_keys": {"type": "integer", "minimum": 1, "maximum": 1000}
    }
  }
}
```

The `enum` is computed per-request from the tenant header, so tenant A
never sees tenant B's handles.

---

## 3. Discovery (`cf-sidekick`)

An **embedded** MCP server (no connection, no handle needed to call it —
just like Pinkfish's `pinkfish-sidekick`) that helps an agent go from a
task description to the right `(tool, connection)`.

### 3.1 `capabilities_discover`

Natural-language search over the catalog.

**Input**
```json
{"query": "read the files dropped in our ingest bucket", "limit": 5}
```

**Output** (ranked)
```json
{
  "matches": [
    {
      "tool": "aws-s3__list_objects",
      "title": "AWS S3 · list objects",
      "score": 0.82,
      "connector": "aws-s3",
      "connections": [
        {"handle": "cxn_k7q2f8x3m1a9", "name": "aws-s3-prod"},
        {"handle": "cxn_9m1a3x8f2q7k", "name": "aws-s3-eu"}
      ],
      "hint": "Call tools/call with name=aws-s3__list_objects and a connection handle."
    }
  ]
}
```

- Results are **scoped to the caller's tenant** and to tools the tenant is
  actually allowed to call (respects the whitelist + scope grammar).
- `connections` lists the handles the agent can pass — closing the loop
  from "which tool" to "which account".

### 3.2 `capability_details`

Given tool names, return full input schemas + whether a handle is required.

**Input** `{"tools": ["aws-s3__list_objects"]}`
**Output** the same `inputSchema` shown in §2.5, plus
`"connection_required": true|false` per the §2.4 rules.

### 3.3 Ranking — build in two tiers

| Tier | Method | When |
|---|---|---|
| **v1 (ship first)** | Deterministic lexical scoring over `tool_name` + `title` + `description` + `connector` (token overlap / BM25-lite). Zero external deps, offline-safe, unit-testable. | Phase D2 |
| **v2 (optional)** | Embed the catalog metadata into **Enterprise Memory** (the P6 pipeline we already have) and do vector search; fall back to v1 when memory is unavailable. | Phase D4 |

v1 is intentionally boring and correct; it needs no model and works in CI.

---

## 4. Server-side model changes

### 4.1 Generalize the dispatcher map

Replace the single-name map with a per-connection set:

```python
# from
connection_names: dict[tuple[str, str], str]
# to
connection_handles: dict[tuple[str, str], list[ConnectionRef]]
#   ConnectionRef = (handle, name, instance_id)
```

Populated from the control-plane at boot **and** refreshed lazily (so a
connection created after boot becomes callable without a restart —
resolve-by-handle already hits `GET /v1/connectors`).

### 4.2 Where exposure is declared

Keep the **explicit whitelist** invariant (`docs/architecture/mcp-tool-plane.md`).
Two supported ways to expose a connection for MCP:

1. **Seed (compose)** — extend the existing `CF_MCP_*` knobs to accept a
   comma-list of connections, e.g.
   `CF_MCP_S3_CONNECTIONS: "aws-s3-prod,aws-s3-eu"`.
2. **Console toggle** — an "Expose via MCP" switch on a connection
   (writes to the `mcp_admin` registry). This is the durable, operator-
   friendly path and pairs with the auto-seed we added for the platform
   MCP server.

Nothing is exposed by default — a connection is MCP-callable only after
one of the above.

---

## 5. Security invariants (non-negotiable)

These extend, and must not weaken, `docs/architecture/mcp-tool-plane.md`:

1. **Tenant binding.** A handle resolves **only** within the caller's
   tenant (from `X-CF-Tenant` / verified JWT `cf_tenant`). A handle from
   another tenant returns `CONNECTION_NOT_FOUND` — identical to a
   nonexistent one (no existence oracle across tenants).
2. **No credentials in the handle.** The handle is a pointer; creds stay
   in Vault and are brokered per-run (Phase 10). The agent never receives
   `vault://` values — anti-passthrough (`_strip_passthrough_tokens`)
   still runs.
3. **Scope is orthogonal.** Authorization to *call the capability* is
   still `mcp:call:<connector>__<capability>` (unchanged). The handle
   only selects *which account* — it never grants capability access.
   Both checks must pass.
4. **Whitelist-first.** A handle for a connection that hasn't been
   exposed via §4.2 is not callable, even if it resolves. Discovery never
   surfaces unexposed connections.
5. **Audit.** The `mcp.tool.invoked` row records the resolved connection
   (handle + instance id) so the console MCP → Invocations tab shows
   *which account* an agent used, not just which tool.

---

## 6. Phased build plan

| Phase | Deliverable | Acceptance |
|---|---|---|
| **D1** | Connection Handle: `handle` on `GET /v1/connectors`; dispatcher resolves `connection` arg → instance (tenant-checked); §2.4 selection rules; strip arg before `:execute`. | `aws-s3__list_objects` runs against a named handle; wrong-tenant handle → `CONNECTION_NOT_FOUND`; single-connection calls still work with no arg. |
| **D2** | `cf-sidekick` embedded server with `capabilities_discover` + `capability_details` (v1 lexical). Tenant-scoped results. | NL query returns the right tool + valid handles; unit tests on ranking + tenant scoping. |
| **D3** | Console: handle column + copy on Connections; "Expose via MCP" toggle; per-tenant `enum` of handles in `tools/list`. | Operator exposes a 2nd S3 connection from the UI; both handles appear in `tools/list` for `dev` only. |
| **D4** *(opt)* | v2 embeddings discovery via Enterprise Memory, with v1 fallback. | Semantic query ("where do invoices land") finds S3 list tool without keyword overlap. |

D1 + D2 deliver the Pinkfish parity you asked for; D3/D4 are polish.

---

## 7. End-to-end example (target state)

```text
Agent: "pull today's files from our EU ingest bucket"

1. tools/call cf-sidekick.capabilities_discover
   { "query": "pull today's files from our EU ingest bucket" }
   -> match: aws-s3__list_objects
      connections: [ {handle: cxn_9m1a3x8f2q7k, name: aws-s3-eu}, ... ]

2. tools/call aws-s3__list_objects
   { "connection": "cxn_9m1a3x8f2q7k", "prefix": "ingest/2026-07-17/" }
   -> northbound-mcp resolves handle -> instance (tenant=dev, pkg=aws-s3)
      -> control-plane :execute -> runtime -> STS AssumeRole -> S3
   -> records: [ {key: "ingest/2026-07-17/orders.jsonl", ...} ]
   -> audit: mcp.tool.invoked {tool, connection: cxn_9m1a3x8f2q7k}
```

Same mental model as Pinkfish (discover → pick account → call), on top of
our governed, whitelist-first, credential-brokered runtime.

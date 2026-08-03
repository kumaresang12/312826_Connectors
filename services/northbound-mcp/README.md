# northbound-mcp

Model Context Protocol (MCP) server that exposes selected connector
capabilities as JSON-RPC 2.0 tools. This is the framework's **primary
agent surface** — an LLM client using the official `mcp` Python SDK
should be able to complete `initialize` → `tools/list` → `tools/call` →
`resources/read` end-to-end.

Landed in Phase 5.5 (whitelist facade over JSON-RPC/HTTP); hardened in
Phase 8 (streamable HTTP, OAuth 2.1 resource server, tool naming, resources
and prompts).

## Transport

Two HTTP entry points sit under `/mcp`:

- **`POST /mcp`** — one JSON-RPC envelope in, one envelope out. Every
  method the server understands is reachable here.
- **`GET /mcp`** — long-lived Server-Sent Events stream for server →
  client notifications. The response echoes an `Mcp-Session-Id` header
  a client can attach to subsequent POSTs to correlate them.

The stdio transport binding remains reserved for local development and
lands with the cookiecutter templates in `tools/cf`.

## Methods

| Method            | Purpose                                                    |
| ----------------- | ---------------------------------------------------------- |
| `initialize`      | Capability handshake; advertises `tools`, `resources`, `prompts`. |
| `tools/list`      | Lists every capability whitelisted for the caller's tenant. |
| `tools/call`      | Dispatches to the runtime plane through a `Dispatcher`.    |
| `resources/list`  | Lists `cf://schema/...` URIs for every visible tool.       |
| `resources/read`  | Reads a `cf://schema/...` or `cf://run/<run_id>` resource.  |
| `prompts/list`    | Lists curated workflow starters.                            |
| `prompts/get`     | Fills a prompt template with the caller's arguments.        |

Malformed envelopes yield the standard JSON-RPC codes
(`-32600`/`-32601`/`-32602`). Framework-specific codes:

| Code    | Meaning                                                                     |
| ------- | --------------------------------------------------------------------------- |
| `-32001` | `TOOL_DISPATCH_FAILED` — downstream dispatch returned an error.              |
| `-32002` | `CAPABILITY_NOT_EXPOSED` — tool/prompt/resource is not visible to the caller.|
| `-32003` | `UNAUTHORIZED` — bearer token is missing, malformed, or verifier rejected it.|
| `-32004` | `FORBIDDEN` — token verified but lacks the required capability scope.        |

## Tool naming

Tools are named **`{connector}__{capability}`** (double underscore). The
Phase 5.5 `{connector}.{capability}` form is still accepted by
`tools/call` for a full deprecation cycle so agents wired against the
old names keep working; `tools/list` advertises the `__` form only.

Every capability visible on this surface MUST be explicitly listed in
the operator-supplied `ToolCatalog` — MCP is a sharp surface and the
default whitelist is empty.

## Auth (Phase 8)

`Settings.auth_mode` selects the resource-server behaviour:

- **`"dev"`** (default) — no OAuth. `X-CF-Tenant` picks the tenant and
  scope checks are skipped. Existing tests use this mode.
- **`"keycloak"`** — a valid `Authorization: Bearer <jwt>` is required
  on every call except `initialize`. The token's `cf_tenant` claim
  wins; if `X-CF-Tenant` is also present it MUST equal the token
  tenant or the request is rejected `-32004 FORBIDDEN` with
  `reason=tenant_mismatch`.

Scope-to-capability mapping is exact:

    mcp:call:<connector>__<capability>       # exact
    mcp:call:<connector>__*                  # connector-wide wildcard
    mcp:call:*                               # server-wide wildcard

The Phase 5.5 `.` scope names (`mcp:call:<connector>.<capability>`) are
also accepted so a token minted against the old naming keeps working.

## Anti-token-passthrough

The MCP layer is the boundary at which inbound Keycloak tokens are
consumed. `tools/call` strips any `secret_refs` value that (a) starts
with `Bearer ` / `Authorization: Bearer` or (b) equals the caller's
inbound JWT verbatim. Stripped keys surface in the response as a
`warnings[]` entry with `code=passthrough_secret_stripped`, and the
downstream connector never sees them. Broker-minted downstream
credentials land in Phase 10 (`libs/cf-auth`, `AuthBroker`).

## See also

- `docs/architecture/mcp-tool-plane.md` — how waves and gates map to scope names.
- `docs/planning/phased_implementation.md` §Phase 8 — full roadmap for this surface.

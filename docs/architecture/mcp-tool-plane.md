# MCP tool plane

The MCP surface (`services/northbound-mcp`) is the framework's primary
agent-facing plane. This note captures the design invariants that other
phases (policy plane, approvals, JIT) depend on.

## Where scopes come from

Every capability in the register has metadata (`Capability.gate`,
`Capability.classification`, `Capability.blast_radius`, `Capability.wave_target`)
that determines whether an agent may call it, and how. Phase 8 wires
the *transport-level* scope gate; Phase 9 layers OPA/OpenFGA policy
on top; Phase 11 handles approvals + JIT.

**The scope name is deterministic** — you never author one by hand:

    mcp:call:<connector>__<capability>

An operator issuing tokens (via Keycloak client-credentials or per-user
Authorization Code) drops the exact list into the client's scope claim.
The MCP server verifies the JWT signature and audience, extracts the
scopes, and denies any `tools/call` whose target scope isn't present
(or covered by a `<connector>__*` / `*` wildcard).

## Wave → scope

The wave metadata on a capability affects **which realm** issues the
token, not the scope grammar. All four waves use the same scope shape:

| Wave | Realm behaviour |
| ---- | --------------- |
| W1 (read-only, HIGH-blast reads) | Standard realm; scope granted broadly. |
| W2 (idempotent WRITE)            | Standard realm; scope granted per-project. |
| W3 (ACTION)                      | Requires `Gate.HUMAN` or `Gate.JIT`; token lives in a short-TTL realm minted only after approval (Phase 11). |
| W4 (event-driven CDC/stream)     | Long-lived service-account realm; scope granted per-connector. |

## Anti-token-passthrough

This is not just a runtime guardrail — it's an architectural invariant.
No component downstream of the MCP layer ever sees the inbound Keycloak
token. Connectors receive:

- Their own broker-minted credential (Phase 10 `libs/cf-auth`).
- A `VerifiedPrincipal.subject` + `tenant` for audit logging.
- Nothing else from the JWT.

The MCP layer enforces this on `tools/call` by inspecting
`secret_refs` and stripping any bearer-looking value. See
`_strip_passthrough_tokens` in `services/northbound-mcp/src/northbound_mcp/app.py`.

## Resource URI grammar

MCP resources are read-only, addressable data. We surface two kinds:

    cf://schema/<connector>/<capability>       # tool inputSchema
    cf://run/<run_id>                          # run log

Other URI schemes are refused with `CAPABILITY_NOT_EXPOSED` so an
agent can't tunnel arbitrary URLs through the resource layer.

## Prompt library

Three curated prompts ship in Phase 8 (defined in
`services/northbound-mcp/src/northbound_mcp/resources.py`):

- `list-unpaid-invoices`
- `diff-salesforce-vs-postgres`
- `replay-dlq-for-connector`

Prompts are deliberately *not* per-tenant — they are workflow starters,
not credentials. Tenant scoping happens at `tools/call` time.

## Contract test

`services/northbound-mcp/tests/test_mcp_sdk_contract.py` drives the
server with the official `mcp` Python SDK. Install the optional
`contract` extra (`pip install -e services/northbound-mcp[contract]`)
to run it locally; CI enables it via the same extra.

## What's next (Phase 9+)

Phase 8 sits between Phase 5.5 (whitelist facade) and:

- **Phase 9** — OPA/OpenFGA policy plane. Scope gate becomes a
  precondition, not the final word; OPA decides on residency, SoD,
  blast radius, wave, and change windows.
- **Phase 10** — Vault auth broker. Every downstream credential is
  minted per run; the MCP anti-passthrough guard is a defense-in-depth
  backstop against future regressions.
- **Phase 11** — Approvals + JIT. `Gate.HUMAN`/`Gate.JIT` capabilities
  suspend the run and publish a Teams Adaptive Card; the JIT credential
  is minted only after the approver signs off.

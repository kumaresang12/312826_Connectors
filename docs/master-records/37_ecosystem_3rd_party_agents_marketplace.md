# Ecosystem — 3rd-party agents / Marketplace (MCP-by-URL)

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `services/control-plane-api/…/routers/mcp_admin.py`, `web-console/src/routes/mcp-servers.tsx`.

| Field | Value |
|---|---|
| Domain | Ecosystem |
| Implementation | MCP-by-URL registry |
| Plan phase | W2+ |
| Sourcing | Broker |
| **Overall status** | 🟡 **Partial** — admin registry + discovery + test proxy exist; policy-plane routing/entitlements not wired |

## Plan says
- **HOW**: **MCP-by-URL registry** — provenance-vetted external MCP servers (AWS Marketplace, Genesys/Pinkfish AppFoundry) behind our OPA/OpenFGA plane; pinned tool-list hash + drift alerts.
- **Auth**: Per-server OAuth/token.
- **Direction**: Call.

## What's built (code audit)
- **In-memory registry**: `GET/POST/DELETE /v1/mcp/servers` (`mcp_admin.py`).
- **Live `tools/list` probe** + **`tools/call` proxy** for console testing.
- **Console UI**: `web-console/src/routes/mcp-servers.tsx`.
- Auto-seeds the platform `northbound-mcp` in compose (`CF_CONTROL_MCP_SEED_SERVER_URL`).

## Coverage (plan vs built)
| Aspect | Plan | Built |
|---|---|---|
| Register external MCP by URL | ✓ | ✅ |
| Discover tools / test call | ✓ | ✅ |
| Policy-plane routing of agent calls | ✓ | ❌ |
| OpenFGA per-server entitlements | ✓ | ❌ |
| Pinned tool-hash + drift alerts | ✓ | ❌ |

## Gaps / deviations
1. Registry is **in-memory** (not durable) and lacks provenance vetting.
2. **No policy-plane routing** of agent `tools/call` through vetted external servers; no OpenFGA entitlements; no tool-list hash pinning / drift alerts.

## Upgrade path (to production)
1. Persist the registry; add provenance vetting on registration.
2. Route external `tools/call` through the **policy plane** with **OpenFGA** per-server grants.
3. Pin **tool-list hash** per server and alert on drift.

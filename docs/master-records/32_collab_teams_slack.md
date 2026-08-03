# Collab — Teams / Slack

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Sources: `connectors/microsoft-teams`, `connectors/slack`, `services/approvals`, `libs/cf-approvals`.

| Field | Value |
|---|---|
| Domain | Collab |
| Connector package(s) | `microsoft-teams` **v0.1.0**, `slack` **v0.1.0** + `services/approvals` |
| Plan phase | W1 (Foundation in practice) |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — R + post_message built; the **approval surface** exists in code but ships defaulting to stdout, not Teams/Slack |

## Plan says
- **HOW**: **P1** Graph/Bot tools (notify, chat, MIM bridge) **+ the platform approval surface**: Adaptive Card → webhook → Temporal signal; build first — it gates every human/jit approval everywhere.
- **Auth**: Entra app registration, scoped Graph perms, admin consent.
- **Direction**: **R / W**.

## What's built (code audit)
**`microsoft-teams`**: `list_teams`, `list_channels`, `list_channel_messages` (R), `post_message` (W). Entra OAuth2 client-credentials, `client_secret` in Vault.
**`slack`**: `list_channels`, `list_users`, `get_channel_history` (R), `post_message` (W). Bot token (`xoxb-…`) in Vault.
**`services/approvals`**: generic approval service — pending/grant/deny, signed tokens, bus publish (`cf.approvals.granted/denied`). **`TeamsApprovalChannel` (Adaptive Card + Action.Http)** and **`SlackApprovalChannel` (Block Kit)** are implemented but `create_app()` wires **`StdoutApprovalChannel` only** by default.

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | teams/channels/messages |
| W (notify/chat) | ✓ | ✅ | `post_message` both |
| Approval surface | ✓ (Foundation) | 🟡 | code exists; default channel is stdout |
| MIM bridge | ✓ | ❌ | not built |

## Gaps / deviations
1. **Approval surface not the default deployed channel** — Teams/Slack Adaptive-Card approval chain exists but `__main__` doesn't configure it; runtime defaults to stdout. This is the plan's critical-path item ("gates everything").
2. No MIM bridge; no inbound Events API/webhook lane; no `classification` on `post_message`.

## Upgrade path (to production)
1. **Wire the Teams/Slack approval channel** in `services/approvals/__main__` (env-configured), replacing stdout — unblocks every human/jit gate (§4.1 critical path).
2. Entra app registration + admin consent for Graph scopes; Teams app manifest approval; Slack app + scopes.
3. Add MIM bridge if in scope; set `classification` on writes.

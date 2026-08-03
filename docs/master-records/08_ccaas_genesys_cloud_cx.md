# CCaaS — Genesys Cloud CX

> Master record · row derived from `../planning/connector_integration_plan.md` §2 + code audit (2026-07-29).
> Source: `connectors/genesys/src/…/connector.py`.

| Field | Value |
|---|---|
| Domain | CCaaS |
| Connector package | `genesys` **v0.1.0** |
| Plan phase | W1 |
| Sourcing | Vendor-official |
| **Overall status** | 🟡 **Partial** — R + routing-status Action built; Event (notifications/EventBridge) and Stream (AudioHook) lanes not built |

## Plan says
- **HOW**: **P1** Platform API tools; **P2** Notification websocket + EventBridge → bus; **P3** AudioHook/Agent Assist on low-latency media path to model gateway; tools namespaced `genesys__*`.
- **Auth**: OAuth client-credentials, role–division least-priv, CIDR-restricted.
- **Direction**: **R / W / Action / Stream**.

## What's built (code audit)
| Capability | Mode | Lane |
|---|---|---|
| `list_users` | BATCH | R |
| `list_queues` | BATCH | R |
| `get_user` | REQUEST_RESPONSE | R |
| `set_routing_status` | REQUEST_RESPONSE | Action (agent presence) |

- **Auth implemented**: OAuth2 client-credentials (`client_secret` in Vault) → token at `{login}/oauth/token` → Bearer on Platform API. ✅ (role–division least-priv + CIDR are client-side config).
- **Ingestion**: none. **Tests**: 1 file (~24 tests).

## Direction coverage (plan vs built)
| Lane | Plan | Built | Note |
|---|---|---|---|
| R | ✓ | ✅ | users/queues |
| W/Action | ✓ | ✅ (partial) | `set_routing_status` only |
| Event (P2 notifications/EventBridge) | ✓ | ❌ | not built |
| Stream (P3 AudioHook) | ✓ | ❌ | not built |

## Gaps / deviations
1. **No P2 event lane** (Notification websocket / EventBridge → bus).
2. **No P3 media/stream lane** (AudioHook/Agent Assist → model gateway) — and the model gateway itself is out of this repo.
3. Limited action surface (routing status only). No `classification`.

## Upgrade path (to production)
1. Add the **Notification websocket + EventBridge** intake → `southbound-events` → `cf.events.*`.
2. Add media **AudioHook** stream once a model gateway exists (external).
3. Broaden actions (interaction/queue ops) with approvals + `classification`.
4. OAuth client with least-priv role–division pairs + CIDR + **PRC/no-China-region** decision (per §W1 + §4.5).

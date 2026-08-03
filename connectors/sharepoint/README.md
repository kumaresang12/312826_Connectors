# cf-connector-sharepoint

SharePoint connector — the **Batch document (P6)** lane reference from
`docs/planning/top_priority.md` (Priority 1). Primary value is knowledge
ingestion; `sync_documents` keeps a per-drive Graph delta cursor fresh.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `sync_documents` | batch (paginated, **resumable**) | Graph `/drives/{id}/root/delta`; checkpoints the `@odata.deltaLink` as the durable cursor. |
| `list_sites` | batch (paginated) | Graph `/sites?search=…`, follows `@odata.nextLink`. |
| `get_item` | request/response | Single driveItem metadata by `item_id`. |

## Auth

**Microsoft Entra client-credentials** (application permissions). The
connector fetches an app-only token from
`{login}/{tenant_id}/oauth2/v2.0/token` with scope
`https://graph.microsoft.com/.default` using the Vault-held
`client_secret`, then sends `Authorization: Bearer <token>` on every
Graph call.

Recommended application permissions (read scope): `Sites.Read.All`,
`Files.Read.All` (admin consent required).

All secrets resolve from Vault (`vault://…`); nothing static in config.

### Config

| Field | Required | Description |
|---|---|---|
| `tenant_id` | ✅ | Entra tenant (GUID or domain). |
| `client_id` | ✅ | Entra app registration id. |
| `client_secret` | ✅ (secret) | App client secret. |
| `drive_id` | | Document library id (one of `drive_id`/`site_id` required for drive-scoped tools). |
| `site_id` | | Site id; falls back to its default drive. |
| `graph_base_url` | | Defaults to `https://graph.microsoft.com/v1.0`. |
| `login_base_url` | | Defaults to `https://login.microsoftonline.com`. |
| `page_size` | | Items per Graph page (`$top`, default 100). |

## Cursor / resume

`sync_documents` stores the Graph `@odata.deltaLink` in the checkpoint
token (JSON). On resume it GETs that deltaLink directly, so it only sees
changes since the last run — the same durable-cursor contract
`postgres-cdc` proves with the replication slot.

## Testing

Every unit test injects a fake `HTTPClient`, so the suite never touches
Microsoft Graph:

```bash
uv run --extra dev pytest connectors/sharepoint -q
```

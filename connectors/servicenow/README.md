# cf-connector-servicenow

ServiceNow connector — the **API-tool (P1)** lane reference from
`docs/planning/top_priority.md` (Priority 2).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_incidents` | batch (paginated) | Table API `incident`, offset pagination, optional encoded `query`. |
| `list_changes` | batch (paginated) | Table API `change_request`, offset pagination. |
| `get_record` | request/response | Single record by `sys_id` from any `table` (defaults to `default_table`). |
| `sync_kb` | batch (paginated, **resumable**) | `kb_knowledge` incremental sync; checkpoints the `sys_updated_on` high-water mark per page. |

## Auth

**OAuth2 client-credentials** (default) against
`{instance_url}/oauth_token.do`. The connector performs the token
exchange itself using the Vault-held `client_secret`, then sends
`Authorization: Bearer <token>` on every Table-API call. A `password`
grant is also supported (`grant_type=password` + a `username` config
value and a `password` secret).

All secrets resolve from Vault (`vault://…`); nothing static in config.

### Config

| Field | Required | Description |
|---|---|---|
| `instance_url` | ✅ | e.g. `https://dev12345.service-now.com`. |
| `client_id` | ✅ | OAuth application client id. |
| `client_secret` | ✅ (secret) | OAuth client secret. |
| `grant_type` | | `client_credentials` (default) or `password`. |
| `username` | | User for the password grant. |
| `password` | (secret) | Required only for the password grant. |
| `token_url` | | Override; defaults to `{instance_url}/oauth_token.do`. |
| `default_table` | | Table used by `get_record` when unset (`incident`). |
| `page_size` | | Records per Table-API page (default 100). |

## Cursor / resume

`sync_kb` keeps a `sys_updated_on` high-water mark in the checkpoint
token (JSON). On resume it filters `sys_updated_on>{watermark}` and
orders ascending — the same durable-cursor contract `postgres-cdc`
proves with the replication slot.

## Testing

Every unit test injects a fake `HTTPClient`, so the suite never touches
the network:

```bash
uv run --extra dev pytest connectors/servicenow -q
```

# cf-connector-confluence

Atlassian **Confluence Cloud** connector — the Foundation *knowledge-corpus*
lane companion to SharePoint and ServiceNow KB.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `sync_pages` | BATCH (pagination) | Cursor-paginated walk of the v2 pages API. Emits one normalized record per page. The Enterprise Memory ingestion lane (`pages` corpus). |
| `list_spaces` | BATCH (pagination) | Enumerate spaces via the v2 spaces API. |
| `get_page` | REQUEST_RESPONSE | Fetch one page (metadata + body) by id. |

## Auth

Confluence Cloud **Basic auth**: `Authorization: Basic base64(email:api_token)`.
The `api_token` is a Vault-backed secret; `email` is the Atlassian account
email. Create the token at <https://id.atlassian.com/manage-profile/security/api-tokens>.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | yes | Site base URL **without** `/wiki`, e.g. `https://your-domain.atlassian.net`. |
| `email` | yes | Atlassian account email. |
| `space_id` | no | Scope `sync_pages` to a single space id. Empty ⇒ all readable spaces. |
| `body_format` | no | `storage` (default), `atlas_doc_format`, or `view`. |
| `page_size` | no | `limit` per page, `1..250` (default 50). |
| `api_token` | yes (secret) | Vault ref, e.g. `vault://secret/data/tenants/<t>/connectors/confluence/<conn>#api_token`. |

## Ingestion

`sync_pages` drives the `pages` corpus. The record is normalized so the
ingestion adapter can key the delta on `updated_at` and upsert by `id`; `body`
carries the storage-format XHTML (parsed downstream into chunks) and `url` the
citation link.

## Tests

```bash
pytest connectors/confluence
```

Tests inject a fake `HTTPClient`, so they never touch Atlassian.

# cf-connector-entra-id

Microsoft **Entra ID (Azure AD)** directory-read connector — the Foundation
*identity-context* lane. Read-only: it surfaces directory users and groups so
other planes can reason about who a caller is, with **no writes and no
ingestion corpus** (IAM provisioning stays out of scope).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_users` | BATCH (pagination) | Directory users with a bounded `$select` projection. |
| `list_groups` | BATCH (pagination) | Directory groups. |
| `list_group_members` | BATCH (pagination) | Members of a group (`group_id` input). |
| `get_user` | REQUEST_RESPONSE | One user by id or UPN. |

## Auth

Microsoft Entra **client-credentials** (application permissions), identical to
the SharePoint connector. Grant `User.Read.All` and `Group.Read.All` on the
app registration and admin-consent them. The `client_secret` is a Vault-backed
secret.

## Config

| Field | Required | Description |
|---|---|---|
| `tenant_id` | yes | Entra tenant id (GUID or verified domain). |
| `client_id` | yes | App registration (application) id. |
| `graph_base_url` | no | Graph base URL (default `https://graph.microsoft.com/v1.0`). |
| `login_base_url` | no | Entra login base URL. |
| `user_select` | no | Comma-separated `$select` projection for user reads. |
| `page_size` | no | `$top` per page, `1..999` (default 100). |
| `client_secret` | yes (secret) | Vault ref, e.g. `vault://secret/data/tenants/<t>/connectors/entra-id/<conn>#client_secret`. |

## Tests

```bash
pytest connectors/entra-id
```

Tests inject a fake `HTTPClient`, so they never touch Microsoft Graph.

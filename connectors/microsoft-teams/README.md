# cf-connector-microsoft-teams

**Microsoft Teams** connector over Microsoft Graph — Wave 1 *collaboration*
lane (notifications, approvals, MIM bridge).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_teams` | BATCH (pagination) | `GET /teams`, `@odata.nextLink`. |
| `list_channels` | BATCH (pagination) | `GET /teams/{team}/channels`. |
| `list_channel_messages` | BATCH (pagination) | `GET /teams/{team}/channels/{channel}/messages`. |
| `post_message` | REQUEST_RESPONSE | `POST …/channels/{channel}/messages` (the action/write lane). |

## Auth

**Entra client-credentials** (application permissions) — the same app-only flow
the Entra ID and SharePoint connectors use. The `client_secret` is a Vault-backed
secret; the connector fetches an app-only Graph token and presents it as a
bearer token. Grant application permissions appropriate to the capabilities you
use (e.g. `Team.ReadBasic.All`, `Channel.ReadBasic.All`,
`ChannelMessage.Read.All`, `ChannelMessage.Send`).

## Config

| Field | Required | Description |
|---|---|---|
| `tenant_id` | yes | Entra tenant id (GUID or verified domain). |
| `client_id` | yes | Entra app registration id. |
| `graph_base_url` | no | Graph base URL (default `https://graph.microsoft.com/v1.0`). |
| `login_base_url` | no | Entra login/token base URL. |
| `default_team_id` | no | Default team id for channel/message capabilities. |
| `default_channel_id` | no | Default channel id for message capabilities. |
| `page_size` | no | `$top` per page, `1..50` (default 50). |
| `client_secret` | yes (secret) | Vault ref for the app client secret. |

## `post_message` input

```json
{"team_id": "…", "channel_id": "…", "text": "hello", "content_type": "text"}
```

`content_type` is `text` (default) or `html`; `team_id`/`channel_id` fall back
to the config defaults when omitted.

## Tests

```bash
pytest connectors/microsoft-teams
```

Tests inject a fake `HTTPClient`, so they never touch Microsoft Graph.

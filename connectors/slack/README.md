# cf-connector-slack

**Slack** Web API connector — Wave 1 *collaboration* lane (notifications,
approvals, MIM bridge).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_channels` | BATCH (pagination) | `conversations.list`, cursor pagination. |
| `list_users` | BATCH (pagination) | `users.list`, cursor pagination. |
| `get_channel_history` | BATCH (pagination) | `conversations.history` for a `channel`. |
| `post_message` | REQUEST_RESPONSE | `chat.postMessage` (the action/write lane). |

## Auth

A **Slack bot token** (`xoxb-…`) presented as `Authorization: Bearer <token>`.
The token is a Vault-backed secret. Grant scopes appropriate to the
capabilities you use (e.g. `channels:read`, `users:read`, `channels:history`,
`chat:write`).

> Slack's Web API returns HTTP 200 with `{"ok": false, "error": "..."}` for
> logical failures; the connector maps both the HTTP status and the `error`
> code onto the SDK error taxonomy.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | no | Web API base URL (default `https://slack.com/api`). |
| `default_channel` | no | Default channel id for `post_message`/`get_channel_history`. |
| `page_size` | no | `limit` per page, `1..1000` (default 100). |
| `bot_token` | yes (secret) | Vault ref, e.g. `vault://secret/data/tenants/<t>/connectors/slack/<conn>#bot_token`. |

## `post_message` input

```json
{"channel": "C0123", "text": "hello from the connector", "thread_ts": "optional"}
```

## Tests

```bash
pytest connectors/slack
```

Tests inject a fake `HTTPClient`, so they never touch Slack.

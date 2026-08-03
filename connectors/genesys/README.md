# cf-connector-genesys

**Genesys Cloud CX** connector — Wave 2 *Service Desk / CCaaS* lane
(R / W / Action). Covers the Platform API request/response surface; real-time
voice/AudioHook streaming is out of scope.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_users` | BATCH (pagination) | `pageNumber` envelope. |
| `list_queues` | BATCH (pagination) | Routing queues, `pageNumber` envelope. |
| `get_user` | REQUEST_RESPONSE | Fetch one user by id. |
| `set_routing_status` | REQUEST_RESPONSE | Set an agent's presence (action lane). |

## Auth

**OAuth2 client-credentials**: the Vault-held `client_secret` is exchanged at
`{login_base_url}/oauth/token` (HTTP Basic `client_id:client_secret`,
`grant_type=client_credentials`); Platform API calls carry
`Authorization: Bearer <token>`.

## Config

| Field | Required | Description |
|---|---|---|
| `client_id` | yes | Genesys OAuth client id. |
| `api_base_url` | no | Region API base (default `https://api.mypurecloud.com`). |
| `login_base_url` | no | Region login base (default `https://login.mypurecloud.com`). |
| `page_size` | no | Items per page, `1..500` (default 100). |
| `client_secret` | yes (secret) | Vault ref for the OAuth client secret. |

## Inputs

```jsonc
// list_users / list_queues
{"max_events": 500}
// get_user
{"user_id": "9f3c…"}
// set_routing_status  (status ∈ IDLE, OFFLINE, BUSY, AWAY, MEAL, TRAINING, COMMUNICATING)
{"user_id": "9f3c…", "status": "AWAY"}
```

## Tests

```bash
pytest connectors/genesys
```

Tests inject a fake `HTTPClient`, so they never touch Genesys.

# cf-connector-mulesoft

**MuleSoft (Anypoint iPaaS)** connector — Wave 1 *iPaaS / middleware* lane. The
intent is to **coexist** with the client's existing integration layer and
expose it as MCP, not duplicate integrations.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_applications` | BATCH (pagination) | GET `applications_path`, limit/offset. |
| `list_apis` | BATCH (pagination) | GET `apis_path`. |
| `get_application` | REQUEST_RESPONSE | GET `applications_path/{id}`. |
| `trigger_flow` | REQUEST_RESPONSE | POST a payload to a caller-supplied `flow_path` (action lane). |

Pagination reads records from the first present of
`data`/`items`/`results`/`applications`/`apis`/`assets` (or a bare JSON array),
advancing by `limit`/`offset` until a short page.

## Auth

**Anypoint connected-app client-credentials.** The `client_secret` is a
Vault-backed secret; the connector fetches a token from `token_url` with
`grant_type=client_credentials` and presents it as a bearer token.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | no | Anypoint API base URL. |
| `token_url` | no | Client-credentials token URL. |
| `client_id` | yes | Connected-app client id. |
| `applications_path` / `apis_path` | no | Resource paths. |
| `page_size` | no | Items per page, `1..500` (default 100). |
| `client_secret` | yes (secret) | Vault ref for the connected-app secret. |

## `trigger_flow` input

```json
{"flow_path": "/api/v1/orders/reprocess", "payload": {"orderId": "123"}}
```

## Tests

```bash
pytest connectors/mulesoft
```

Tests inject a fake `HTTPClient`, so they never touch Anypoint.

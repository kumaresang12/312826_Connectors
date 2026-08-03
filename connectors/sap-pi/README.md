# cf-connector-sap-pi

**SAP PI / PO** (Process Integration / Process Orchestration) connector for
**interface message monitoring** — the SAP PI/PO row of the integration
landscape (Read → Action, Wave 2, ERP integration lane).

## Capabilities

| Capability          | Mode              | Notes |
| ------------------- | ----------------- | ----- |
| `list_messages`     | BATCH             | Enumerates integration messages over a time window, following cursor pagination. |
| `get_message`       | REQUEST_RESPONSE  | Fetches a single message by id. |
| `reprocess_message` | REQUEST_RESPONSE  | The action lane. Resends or restarts a failed message. |

### Safety guardrail

The action is limited to non-destructive reprocessing — `resend` or `restart`
only. `cancel` / `delete` / `expire` are rejected in `plan`, so the connector
cannot purge or cancel messages.

## Auth

**HTTP Basic** with a PI/PO technical/monitoring user (`username` in config +
Vault-held `password`). The password is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | PI/PO domain base URL. Must be `https://`. |
| `messages_path`  | string  | no       | Message-monitoring path (default `/mdt/messages`). |
| `reprocess_path` | string  | no       | Reprocess action path (default `/mdt/messages/reprocess`). |
| `username`       | string  | yes      | PI/PO technical/monitoring user. |
| `page_size`      | integer | no       | Messages per page (1..1000, default 100). |
| `password`       | secret  | yes      | PI/PO user password (Vault KV). |

## Inputs

- `list_messages`: `status`, `interface`, `from_time`, `to_time`, `page_size`, `max_events`.
- `get_message`: `message_id` (required).
- `reprocess_message`: `message_id` (required), `action` (`resend` | `restart`, default `resend`), `note`.

## Tests

```bash
uv run pytest connectors/sap-pi/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no PI/PO domain is contacted.

# cf-connector-mdm

Vendor-agnostic **Mobile Device Management** connector over a management REST
API (Workspace ONE / Jamf / SOTI / Ivanti style) — the MDM row of the
integration landscape (Read → Action).

## Capabilities

| Capability             | Mode              | Notes |
| ---------------------- | ----------------- | ----- |
| `list_devices`         | BATCH             | Enumerates managed devices, following offset pagination. |
| `get_device`           | REQUEST_RESPONSE  | Fetches a single managed device by id. |
| `send_device_command`  | REQUEST_RESPONSE  | The action lane. Sends a bounded, non-destructive command. |

### Safety guardrail

`send_device_command` only allows non-destructive commands — `LOCK`,
`CLEAR_PASSCODE`, `SYNC`, `RESTART`, `LOCATE`, `SHUT_DOWN`. Destructive commands
(`WIPE`, `ENTERPRISE_WIPE`, `ERASE`, `RETIRE`, `UNENROLL`, `FULL_WIPE`) are
explicitly refused in `plan()`, so a caller can't turn the connector into a
fleet kill-switch.

## Auth

**OAuth2 client-credentials**. The Vault-held `client_secret` is resolved at run
time and exchanged at `token_url` (form-encoded `grant_type=client_credentials`
with `client_id` / `client_secret` in the body). Every API call then carries
`Authorization: Bearer <token>`.

## Config

| Field           | Type    | Required | Description |
| --------------- | ------- | -------- | ----------- |
| `base_url`      | string  | yes      | MDM management API base URL. Must be `https://`. |
| `token_url`     | string  | yes      | OAuth2 token endpoint. Must be `https://`. |
| `client_id`     | string  | yes      | OAuth client id. |
| `scope`         | string  | no       | Optional OAuth scope. |
| `devices_path`  | string  | no       | Device resource path (default `/devices`). |
| `page_size`     | integer | no       | Devices per page (1..1000, default 100). |
| `client_secret` | secret  | yes      | OAuth client secret (Vault KV). |

## Inputs

- `list_devices`: `platform`, `compliance`, `page_size`, `max_events`.
- `get_device`: `device_id` (required).
- `send_device_command`: `device_id` (required), `command` (required; one of the
  allowed commands above).

## Tests

```bash
uv run pytest connectors/mdm/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no MDM server is contacted.

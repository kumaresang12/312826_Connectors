# cf-connector-network-controller

Vendor-agnostic **network management / controller** connector over a controller
REST API (Cisco Catalyst Center/DNA-C · Meraki Dashboard · Arista CloudVision ·
Juniper Mist style) — the "Network management / controller" row of the
integration landscape (R / Action, Wave 3, network lane).

This is the **highest blast-radius** lane ("graduates last"), so the action
surface is deliberately tiny.

## Capabilities

| Capability                   | Mode              | Notes |
| ---------------------------- | ----------------- | ----- |
| `list_devices`               | BATCH             | Enumerates managed network devices, following cursor pagination. |
| `get_device`                 | REQUEST_RESPONSE  | Fetches a single device by id. |
| `list_interfaces`            | BATCH             | Enumerates a device's interfaces (`device_id` required). |
| `set_interface_admin_state`  | REQUEST_RESPONSE  | The action lane. Toggles one interface up/down. |

### Safety guardrail

`set_interface_admin_state` accepts only `up` or `down` for exactly one
(device, interface) pair. There is **no config push, no reload/reboot, no
firmware op, and nothing fleet-wide** — any other verb is rejected in `plan`.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | Network controller API base URL. Must be `https://`. |
| `devices_path`   | string  | no       | Devices path (default `/devices`). |
| `api_key_header` | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix` | string  | no       | Value prefix (default `Bearer `). |
| `page_size`      | integer | no       | Items per page (1..1000, default 100). |
| `api_key`        | secret  | yes      | Network controller API key / token (Vault KV). |

## Inputs

- `list_devices`: `status`, `site`, `page_size`, `max_events`.
- `get_device`: `device_id` (required).
- `list_interfaces`: `device_id` (required), `page_size`, `max_events`.
- `set_interface_admin_state`: `device_id` (required), `interface` (required), `admin_state` (`up` | `down`, required), `note`.

## Tests

```bash
uv run pytest connectors/network-controller/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no controller is contacted.

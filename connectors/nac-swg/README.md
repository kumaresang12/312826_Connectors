# cf-connector-nac-swg

Vendor-agnostic **NAC / secure web gateway** connector over a management REST
API (Cisco ISE · Aruba ClearPass · Forescout · Zscaler · Netskope style) — the
"NAC / secure web gateway" row of the integration landscape (R, Wave 3, network
lane).

## Capabilities

| Capability       | Mode              | Notes |
| ---------------- | ----------------- | ----- |
| `list_policies`  | BATCH             | Enumerates access policies, following cursor pagination. |
| `list_endpoints` | BATCH             | Enumerates authenticated endpoints / sessions. |
| `get_endpoint`   | REQUEST_RESPONSE  | Fetches a single endpoint / session by id. |

### Safety guardrail

The connector is **read-only / ops-layer only** — there is no capability that
writes, enforces, quarantines, or mutates access. It only observes posture.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | NAC / SWG management API base URL. Must be `https://`. |
| `policies_path`  | string  | no       | Access policies path (default `/policies`). |
| `endpoints_path` | string  | no       | Endpoints/sessions path (default `/endpoints`). |
| `api_key_header` | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix` | string  | no       | Value prefix (default `Bearer `). |
| `page_size`      | integer | no       | Items per page (1..1000, default 100). |
| `api_key`        | secret  | yes      | NAC / SWG API key / token (Vault KV). |

## Inputs

- `list_policies`: `status`, `policy`, `page_size`, `max_events`.
- `list_endpoints`: `status`, `policy`, `page_size`, `max_events`.
- `get_endpoint`: `endpoint_id` (required).

## Tests

```bash
uv run pytest connectors/nac-swg/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no NAC / SWG is contacted.

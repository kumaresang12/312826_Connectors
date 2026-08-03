# cf-connector-software-dist

Vendor-agnostic **Software distribution / imaging** connector over a management
REST API (SCCM/MECM · Intune Win32 · Tanium Deploy · BigFix style) — the
"Software distribution / imaging" row of the integration landscape
(Read → Action, Wave 2, endpoint/EUC lane).

## Capabilities

| Capability          | Mode              | Notes |
| ------------------- | ----------------- | ----- |
| `list_packages`     | BATCH             | Enumerates the software catalog, following cursor pagination. |
| `get_package`       | REQUEST_RESPONSE  | Fetches a single package by id. |
| `list_deployments`  | BATCH             | Enumerates deployments (optionally filtered by `package_id`). |
| `deploy_package`    | REQUEST_RESPONSE  | The action lane. Deploys a package to a target collection/device group (a bounded, staged rollout). |

### Safety guardrail

The action surface is deliberately just `deploy_package` — a bounded, staged
rollout to a named target. There is **no uninstall / retire / wipe /
imaging-reflash** capability, so the connector cannot remove software or
re-image a fleet.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field              | Type    | Required | Description |
| ------------------ | ------- | -------- | ----------- |
| `base_url`         | string  | yes      | Distribution management API base URL. Must be `https://`. |
| `packages_path`    | string  | no       | Packages path (default `/packages`). |
| `deployments_path` | string  | no       | Deployments path (default `/deployments`). |
| `api_key_header`   | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix`   | string  | no       | Value prefix (default `Bearer `). |
| `page_size`        | integer | no       | Items per page (1..1000, default 100). |
| `api_key`          | secret  | yes      | Distribution API key / token (Vault KV). |

## Inputs

- `list_packages`: `status`, `page_size`, `max_events`.
- `get_package`: `package_id` (required).
- `list_deployments`: `package_id`, `status`, `page_size`, `max_events`.
- `deploy_package`: `package_id` (required), `target` (required), `schedule`, `purpose`.

## Tests

```bash
uv run pytest connectors/software-dist/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no distribution point is contacted.

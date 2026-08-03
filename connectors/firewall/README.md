# cf-connector-firewall

Vendor-agnostic **firewall / secure access** connector over a management REST
API (Palo Alto Panorama · Fortinet FortiManager · Cisco FMC · Check Point style)
— the "Firewall / secure access" row of the integration landscape (R / Action,
Wave 3, network lane).

Security-sensitive; core config is excluded, so the action surface is a single
bounded toggle.

## Capabilities

| Capability        | Mode              | Notes |
| ----------------- | ----------------- | ----- |
| `list_rules`      | BATCH             | Enumerates firewall policy rules, following cursor pagination. |
| `get_rule`        | REQUEST_RESPONSE  | Fetches a single policy rule by id. |
| `list_objects`    | BATCH             | Enumerates address/service objects. |
| `set_rule_status` | REQUEST_RESPONSE  | The action lane. Enables/disables one existing rule. |

### Safety guardrail

`set_rule_status` toggles the `enabled` flag of one existing rule by id —
nothing else. It **cannot create, delete, or rewrite** rules, and `status` must
be `enabled` or `disabled`. Typical use: activate a pre-staged block rule during
an incident, or disable a mis-firing one.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | Firewall management API base URL. Must be `https://`. |
| `rules_path`     | string  | no       | Policy rules path (default `/rules`). |
| `objects_path`   | string  | no       | Address objects path (default `/objects`). |
| `api_key_header` | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix` | string  | no       | Value prefix (default `Bearer `). |
| `page_size`      | integer | no       | Items per page (1..1000, default 100). |
| `api_key`        | secret  | yes      | Firewall management API key / token (Vault KV). |

## Inputs

- `list_rules`: `status`, `policy`, `page_size`, `max_events`.
- `get_rule`: `rule_id` (required).
- `list_objects`: `status`, `policy`, `page_size`, `max_events`.
- `set_rule_status`: `rule_id` (required), `status` (`enabled` | `disabled`, required), `note`.

## Tests

```bash
uv run pytest connectors/firewall/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no firewall is contacted.

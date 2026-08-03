# cf-connector-terraform

Vendor-agnostic **Terraform / IaC** connector over an IaC control API (Terraform
Cloud/Enterprise · Spacelift · Env0 · Scalr style) — the "Terraform / IaC +
state backend" row of the integration landscape (Action, Wave 3, cloud/infra
lane).

## Capabilities

| Capability        | Mode              | Notes |
| ----------------- | ----------------- | ----- |
| `list_workspaces` | BATCH             | Enumerates IaC workspaces, following cursor pagination. |
| `list_runs`       | BATCH             | Enumerates runs (optionally filtered by `workspace_id`). |
| `get_run`         | REQUEST_RESPONSE  | Fetches a single run by id. |
| `create_run`      | REQUEST_RESPONSE  | The action lane. Queues a plan (or plan+apply) run against a workspace. |

### Safety guardrail

`create_run` is limited to **plan / apply**. A destroy run (`is_destroy` /
`destroy=true` / `mode=destroy`) is rejected in `plan`, so the connector can
provision or re-deploy but never tear infrastructure down. It defaults to a
**plan-only** run (`plan_only=true`) so the safe path is the default, and always
sends `is_destroy=false` on the wire.

## Auth

An **API token** presented via a configurable header (default
`Authorization: Bearer <token>`). The token is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field             | Type    | Required | Description |
| ----------------- | ------- | -------- | ----------- |
| `base_url`        | string  | yes      | IaC control API base URL. Must be `https://`. |
| `workspaces_path` | string  | no       | Workspaces path (default `/workspaces`). |
| `runs_path`       | string  | no       | Runs path (default `/runs`). |
| `api_key_header`  | string  | no       | Header for the token (default `Authorization`). |
| `api_key_prefix`  | string  | no       | Value prefix (default `Bearer `). |
| `page_size`       | integer | no       | Items per page (1..1000, default 100). |
| `api_key`         | secret  | yes      | IaC control API token (Vault KV). |

## Inputs

- `list_workspaces`: `status`, `page_size`, `max_events`.
- `list_runs`: `workspace_id`, `status`, `page_size`, `max_events`.
- `get_run`: `run_id` (required).
- `create_run`: `workspace_id` (required), `plan_only` (default `true`), `message`.

## Tests

```bash
uv run pytest connectors/terraform/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no IaC backend is contacted.

# cf-connector-rpa

Vendor-agnostic **RPA platform** connector over a management REST API (UiPath
Orchestrator / Automation Anywhere Control Room / Blue Prism style) — the
"RPA platform (legacy bridge)" row of the integration landscape (Action, W2).

Its role is the **fallback** automation path for no-API / legacy systems. Per
the landscape it is "brittle — fallback only; prefer APIs", so the surface is
intentionally thin.

## Capabilities

| Capability       | Mode              | Notes |
| ---------------- | ----------------- | ----- |
| `list_processes` | BATCH             | Enumerates automations/processes, following offset pagination. |
| `list_jobs`      | BATCH             | Enumerates job runs (optionally filtered by `state`). |
| `start_job`      | REQUEST_RESPONSE  | The action lane. Dispatches a bot run for a process. |

### Safety guardrail

The only side-effecting capability is `start_job` — a bounded dispatch. There is
no stop-all / delete / schedule-mutation capability, so the connector can't be
turned into a fleet controller.

## Auth

**OAuth2 client-credentials**. The Vault-held `client_secret` is resolved at run
time and exchanged at `token_url` (form-encoded `grant_type=client_credentials`).
Every API call then carries `Authorization: Bearer <token>`.

## Config

| Field            | Type    | Required | Description |
| ---------------- | ------- | -------- | ----------- |
| `base_url`       | string  | yes      | RPA management API base URL. Must be `https://`. |
| `token_url`      | string  | yes      | OAuth2 token endpoint. Must be `https://`. |
| `client_id`      | string  | yes      | OAuth client id. |
| `scope`          | string  | no       | Optional OAuth scope. |
| `processes_path` | string  | no       | Processes path (default `/processes`). |
| `jobs_path`      | string  | no       | Jobs path (default `/jobs`). |
| `page_size`      | integer | no       | Items per page (1..1000, default 100). |
| `client_secret`  | secret  | yes      | OAuth client secret (Vault KV). |

## Inputs

- `list_processes`: `page_size`, `max_events`.
- `list_jobs`: `state`, `page_size`, `max_events`.
- `start_job`: `process_id` (required), `inputs` (object), `robot`.

## Tests

```bash
uv run pytest connectors/rpa/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no Orchestrator is contacted.

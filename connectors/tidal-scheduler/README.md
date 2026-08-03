# cf-connector-tidal-scheduler

**Tidal (Job Scheduler)** connector — Wave 1 *batch-ops* lane (batch job
monitoring & restart). The REST shape (jobs + job runs + rerun) is generic and
retargetable via configurable paths for the client-confirmed scheduler.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_jobs` | BATCH (pagination) | GET `jobs_path`, page/limit; optional `status` filter. |
| `list_job_runs` | BATCH (pagination) | GET `jobruns_path`; optional `job_id` filter. |
| `get_job` | REQUEST_RESPONSE | GET `jobs_path/{job_id}`. |
| `rerun_job` | REQUEST_RESPONSE | POST `jobs_path/{job_id}/rerun` (action lane). |

Pagination reads records from the first present of
`data`/`items`/`results`/`jobs`/`jobruns`/`runs` (or a bare array), advancing
by `page` until a short page.

## Auth

**HTTP Basic** — `username` (config) + `password` (Vault-backed secret),
encoded as `Authorization: Basic base64(user:pass)`.

## Config

| Field | Required | Description |
|---|---|---|
| `base_url` | yes | Scheduler REST API base URL. |
| `username` | yes | Basic-auth username (service account). |
| `jobs_path` / `jobruns_path` | no | Resource paths (defaults `/jobs`, `/jobruns`). |
| `page_size` | no | Items per page, `1..1000` (default 100). |
| `password` | yes (secret) | Vault ref for the Basic-auth password. |

## `rerun_job` input

```json
{"job_id": "4711", "parameters": {"BUSINESS_DATE": "2026-07-24"}}
```

## Tests

```bash
pytest connectors/tidal-scheduler
```

Tests inject a fake `HTTPClient`, so they never touch the scheduler.

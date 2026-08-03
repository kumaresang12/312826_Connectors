# cf-connector-backup

Vendor-agnostic **Backup / Data-Protection** connector over a management REST
API (Veeam / Commvault / Rubrik / Cohesity / NetBackup style) — the
data-protection row of the integration landscape (Read → Action).

## Capabilities

| Capability             | Mode              | Notes |
| ---------------------- | ----------------- | ----- |
| `list_backup_jobs`     | BATCH             | Enumerates backup jobs, following cursor pagination. |
| `get_backup_job`       | REQUEST_RESPONSE  | Fetches a single backup job by id. |
| `list_restore_points`  | BATCH             | Enumerates restore points (optionally filtered by `backup_job_id`). |
| `trigger_restore_test` | REQUEST_RESPONSE  | The action lane. Starts a restore-**verification** job for a restore point. |

### Safety guardrail

There is deliberately **no destructive capability** — no delete-backup, no
in-place/production restore, no policy mutation. The only side effect is a
governed restore-verification job (`mode: verify`), which proves recoverability
without touching production data.

## Auth

An **API key / token** presented via a configurable header (default
`Authorization: Bearer <key>`). The key is a Vault-held secret (`vault://…`)
resolved at run time via the injected `SecretResolver`.

## Config

| Field                 | Type    | Required | Description |
| --------------------- | ------- | -------- | ----------- |
| `base_url`            | string  | yes      | Backup management API base URL. Must be `https://`. |
| `jobs_path`           | string  | no       | Backup jobs path (default `/backup/jobs`). |
| `restore_points_path` | string  | no       | Restore points path (default `/restore-points`). |
| `restore_tests_path`  | string  | no       | Restore-test trigger path (default `/restore-tests`). |
| `api_key_header`      | string  | no       | Header for the key (default `Authorization`). |
| `api_key_prefix`      | string  | no       | Value prefix (default `Bearer `). |
| `page_size`           | integer | no       | Items per page (1..1000, default 100). |
| `api_key`             | secret  | yes      | Backup API key / token (Vault KV). |

## Inputs

- `list_backup_jobs`: `status`, `page_size`, `max_events`.
- `get_backup_job`: `backup_job_id` (required).
- `list_restore_points`: `backup_job_id`, `status`, `page_size`, `max_events`.
- `trigger_restore_test`: `restore_point_id` (required), `target`, `note`.

## Tests

```bash
uv run pytest connectors/backup/tests -q --import-mode=importlib
```

Tests inject a fake `HTTPClient`; no backup server is contacted.

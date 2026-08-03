# cf-connector-mssql

**Microsoft SQL Server** connector — the MS SQL row of the integration landscape
(565 instances, "DB verify → ops"). This Wave 2 posture is deliberately
**read-only / verify**.

## Capabilities

| Capability    | Mode  | Notes |
| ------------- | ----- | ----- |
| `query`       | BATCH | Runs a read-only `SELECT`/`WITH` query, paging via `OFFSET`/`FETCH`. |
| `list_tables` | BATCH | Enumerates tables/views from `INFORMATION_SCHEMA.TABLES`. |

### Safety guardrail

`ensure_read_only()` rejects anything that isn't a single `SELECT`/`WITH`
statement — INSERT/UPDATE/DELETE/MERGE/DDL/EXEC and multi-statement batches all
raise `ConfigError` in `plan()` before any I/O. Write/ops graduate to W3 behind
governance; there are **no destructive operations** here.

## Auth

A SQL login: `username` in config + a Vault-held `password` (`vault://…`)
resolved at run time via the injected `SecretResolver`. Use a least-privilege,
read-only login.

## Config

| Field             | Type    | Required | Description |
| ----------------- | ------- | -------- | ----------- |
| `host`            | string  | yes      | SQL Server hostname. |
| `port`            | integer | no       | Port (default 1433). |
| `database`        | string  | yes      | Database name. |
| `username`        | string  | yes      | SQL login (least-privilege, read-only). |
| `encrypt`         | boolean | no       | Encrypt the connection (default true). |
| `page_size`       | integer | no       | Rows per page (1..10000, default 500). |
| `timeout_seconds` | number  | no       | Connection timeout (default 30). |
| `password`        | secret  | yes      | SQL login password (Vault KV). |

## Inputs

- `query`: `sql` (required, read-only), `page_size`, `max_events`.
- `list_tables`: `schema`, `max_events`.

## Backend

DB I/O flows through the injectable `SqlBackend` Protocol. The default
`_PyodbcBackend` (optional `mssql` extra, `pyodbc`) runs on a worker thread; unit
tests inject a fake and never open a socket or need a driver.

## Tests

```bash
uv run pytest connectors/mssql/tests -q --import-mode=importlib
```

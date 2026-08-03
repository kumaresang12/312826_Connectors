# cf-connector-oracle

**Oracle Database** connector — the Oracle row of the integration landscape
(499 instances, "DB verify → ops"). This Wave 2 posture is deliberately
**read-only / verify**.

## Capabilities

| Capability    | Mode  | Notes |
| ------------- | ----- | ----- |
| `query`       | BATCH | Runs a read-only `SELECT`/`WITH` query, paging via `OFFSET`/`FETCH` (Oracle 12c+). |
| `list_tables` | BATCH | Enumerates tables from `all_tables`. |

### Safety guardrail

`ensure_read_only()` rejects anything that isn't a single `SELECT`/`WITH`
statement — DML/DDL/PLSQL (`BEGIN`/`DECLARE`/`CALL`) and multi-statement batches
all raise `ConfigError` in `plan()` before any I/O. Write/ops graduate to W3
behind governance; there are **no destructive operations** here.

## Auth

An Oracle schema login: `username` in config + a Vault-held `password`
(`vault://…`) resolved at run time via the injected `SecretResolver`. The target
is addressed by `host` / `port` / `service_name`. Use a least-privilege,
read-only schema.

## Config

| Field             | Type    | Required | Description |
| ----------------- | ------- | -------- | ----------- |
| `host`            | string  | yes      | Oracle listener hostname. |
| `port`            | integer | no       | Listener port (default 1521). |
| `service_name`    | string  | yes      | Oracle service name (or PDB). |
| `username`        | string  | yes      | Schema login (least-privilege, read-only). |
| `page_size`       | integer | no       | Rows per page (1..10000, default 500). |
| `timeout_seconds` | number  | no       | Connection timeout (default 30). |
| `password`        | secret  | yes      | Schema password (Vault KV). |

## Inputs

- `query`: `sql` (required, read-only), `page_size`, `max_events`.
- `list_tables`: `schema` (owner), `max_events`.

## Backend

DB I/O flows through the injectable `SqlBackend` Protocol. The default
`_OracledbBackend` (optional `oracle` extra, `oracledb`) runs on a worker thread;
unit tests inject a fake and never open a socket or need a driver.

## Tests

```bash
uv run pytest connectors/oracle/tests -q --import-mode=importlib
```

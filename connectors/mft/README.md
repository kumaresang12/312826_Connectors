# cf-connector-mft

**Managed File Transfer (SFTP)** connector — Wave 1 *file-handling* lane
(file-based job handling; R / Action). Reads list/stat files; actions upload
and move/rename them.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_files` | BATCH | Directory listing (`max_events`-capped). |
| `stat_file` | REQUEST_RESPONSE | Metadata for one path. |
| `put_file` | REQUEST_RESPONSE | Upload bytes (action lane). |
| `move_file` | REQUEST_RESPONSE | Rename/move (action lane). |

## Auth

**SFTP** with either a Vault-held `password` or a Vault-held `private_key` (PEM).
`auth_method` (`password` | `key`) selects which secret is used. SFTP I/O goes
through an injectable `SFTPTransport`; the default uses `paramiko` on a worker
thread (install the `sftp` extra). `classify_sftp_error` maps failures onto the
SDK taxonomy: missing path → `NotFoundError`, permission → `TerminalError`,
auth → `AuthError`, connect/disconnect → `TransientTargetError`.

## Config

| Field | Required | Description |
|---|---|---|
| `host` | yes | SFTP server hostname. |
| `port` | no | Port (default 22). |
| `username` | yes | SFTP username. |
| `root_path` | no | Base directory relative paths resolve against. |
| `auth_method` | no | `password` (default) or `key`. |
| `timeout_seconds` | no | Connection timeout (default 30). |
| `password` | conditional | Vault ref (when `auth_method=password`). |
| `private_key` | conditional | Vault ref PEM (when `auth_method=key`). |

## Inputs

```jsonc
// list_files
{"path": "outbound/", "max_events": 500}
// stat_file
{"path": "outbound/report.csv"}
// put_file  (content_base64 OR content text)
{"path": "inbound/order.json", "content": "{\"id\":1}"}
// move_file
{"src": "inbound/order.json", "dst": "processed/order.json"}
```

## Tests

```bash
pytest connectors/mft
```

Tests inject a fake `SFTPTransport`, so they never open a socket (paramiko not
required).

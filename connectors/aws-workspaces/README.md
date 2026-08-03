# cf-connector-aws-workspaces

**AWS WorkSpaces (VDI)** connector — Wave 2 *EUC/VDI* lane (R / Action).
Reads the WorkSpaces estate; the action lane runs the **safe** power ops only.

> **Session-safety guardrail:** only `reboot` / `start` / `stop` — no
> `rebuild` / `terminate` (destructive ops are out of scope).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_workspaces` | BATCH (pagination) | DescribeWorkspaces, `NextToken`, optional `directory_id` scope. |
| `get_workspace` | REQUEST_RESPONSE | Fetch one by `workspace_id`. |
| `reboot_workspace` | REQUEST_RESPONSE | Reboot one WorkSpace (action lane). |
| `start_workspace` | REQUEST_RESPONSE | Start a stopped WorkSpace (action lane). |
| `stop_workspace` | REQUEST_RESPONSE | Stop a running WorkSpace (action lane). |

## Auth

**STS-assumed IAM role, no static keys on the wire** — identical to `aws-s3` /
`aws-compute` / `aws-cost`. Base creds resolved from Vault, `sts:AssumeRole`
when `role_arn` is set (with `external_id` if the trust policy requires it),
else base creds used directly.

## Config

| Field | Required | Description |
|---|---|---|
| `region` | yes | AWS region. |
| `directory_id` | no | Optional WorkSpaces directory scope. |
| `role_arn` | no | IAM role to assume (omit to use base creds directly). |
| `role_session_name` | no | RoleSessionName on `sts:AssumeRole`. |
| `endpoint_url` | no | Override the WorkSpaces/STS endpoint (a mock for local tests). |
| `max_results` | no | Items per page, `1..25` (default 25). |
| `access_key_id` | yes (secret) | Base AWS access key id (Vault ref). |
| `secret_access_key` | yes (secret) | Base AWS secret access key (Vault ref). |
| `external_id` | no (secret) | External ID for `sts:AssumeRole`. |
| `session_token` | no (secret) | Optional base session token. |

## Inputs

```jsonc
// list_workspaces
{"directory_id": "d-9067f7e2ba", "max_events": 500}
// get_workspace / reboot_workspace / start_workspace / stop_workspace
{"workspace_id": "ws-abc123def"}
```

## Tests

```bash
pytest connectors/aws-workspaces
```

Tests inject a fake `AwsWorkspacesBackend`, so they never touch AWS (boto3 not
required).

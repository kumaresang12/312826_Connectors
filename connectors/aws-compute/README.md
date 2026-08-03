# cf-connector-aws-compute

AWS **breadth** connector — the Foundation *cloud/infra* companion to `aws-s3`,
covering the other two services in the integration landscape's AWS row: **EC2**
(compute inventory) and **EventBridge** (event rules + emission).

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_instances` | BATCH (pagination) | EC2 instances flattened from reservations; `NextToken` pagination. |
| `get_instance` | REQUEST_RESPONSE | One EC2 instance by `instance_id`. |
| `list_rules` | BATCH (pagination) | EventBridge rules on the configured bus. |
| `put_events` | REQUEST_RESPONSE | Emit up to 10 events (the action/write lane). |

## Auth

**STS-assumed IAM role, no static keys on the wire** — identical to `aws-s3`.
Base creds are resolved from Vault; when `role_arn` is set the connector calls
`sts:AssumeRole` (presenting `external_id` when the role requires it) and uses
the returned short-lived creds. Point `endpoint_url` at LocalStack for a local
loop.

## Config

| Field | Required | Description |
|---|---|---|
| `region` | yes | AWS region, e.g. `eu-west-2`. |
| `role_arn` | no | IAM role to assume. Omit to use base creds directly. |
| `role_session_name` | no | `RoleSessionName` on `sts:AssumeRole`. |
| `endpoint_url` | no | Override EC2/EventBridge/STS endpoint (LocalStack). |
| `event_bus_name` | no | EventBridge bus for `list_rules`/`put_events` (default `default`). |
| `max_results` | no | Items per describe/list page, `1..1000`. |
| `access_key_id` | yes (secret) | Vault ref. Base key used to assume the role, or directly. |
| `secret_access_key` | yes (secret) | Vault ref. |
| `external_id` | no (secret) | External ID for the role's trust policy. |
| `session_token` | no (secret) | Pre-vended session token. |

## `put_events` input

```json
{"entries": [{"source": "cf.demo", "detail_type": "Ping", "detail": {"hello": "world"}}]}
```

## Tests

```bash
pytest connectors/aws-compute
```

Tests inject a fake `AwsComputeBackend`, so they never touch AWS (no boto3, no
moto). Install the `aws` extra for the real boto3-backed runtime.

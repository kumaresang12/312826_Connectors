# cf-connector-aws-cost

**AWS Cost & Billing (Cost Explorer)** connector — Wave 2 *FinOps* lane
(metering & advisories). **Read-only by design**: the landscape flags
cost-optimisation *execution* as an uncommitted gap, so there is no action lane.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `get_cost_and_usage` | BATCH (pagination) | One record per `ResultsByTime` bucket, follows `NextPageToken`. |
| `get_cost_forecast` | REQUEST_RESPONSE | Projects spend forward over a future window. |

## Auth

**STS-assumed IAM role, no static keys on the wire** — identical to `aws-s3` /
`aws-compute`. Base creds resolved from Vault, `sts:AssumeRole` when `role_arn`
is set (with `external_id` if the trust policy requires it), else base creds are
used directly. The role should carry only read-only Cost Explorer permissions.

## Config

| Field | Required | Description |
|---|---|---|
| `region` | no | Cost Explorer endpoint region (default `us-east-1`). |
| `role_arn` | no | IAM role to assume (omit to use base creds directly). |
| `role_session_name` | no | RoleSessionName on `sts:AssumeRole`. |
| `endpoint_url` | no | Override the CE/STS endpoint (a mock for local tests). |
| `granularity` | no | Default `DAILY` / `MONTHLY` / `HOURLY` (default MONTHLY). |
| `access_key_id` | yes (secret) | Base AWS access key id (Vault ref). |
| `secret_access_key` | yes (secret) | Base AWS secret access key (Vault ref). |
| `external_id` | no (secret) | External ID for `sts:AssumeRole`. |
| `session_token` | no (secret) | Optional base session token. |

## Inputs

```jsonc
// get_cost_and_usage
{
  "time_period": {"start": "2026-06-01", "end": "2026-07-01"},
  "granularity": "MONTHLY",
  "metrics": ["UnblendedCost"],
  "group_by": [{"type": "DIMENSION", "key": "SERVICE"}]
}
// get_cost_forecast
{"time_period": {"start": "2026-07-25", "end": "2026-08-25"}, "metric": "UNBLENDED_COST"}
```

## Tests

```bash
pytest connectors/aws-cost
```

Tests inject a fake `AwsCostBackend`, so they never touch AWS (boto3 not
required).

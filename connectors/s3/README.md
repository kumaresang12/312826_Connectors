# cf-connector-s3

AWS S3 batch object connector — the **cloud SDK (P4)** lane reference
implementation. Lists and reads objects under a bucket/prefix through an
**STS-assumed IAM role** (no static keys on the wire), implementing the
canonical 9-method runtime contract.

## Capabilities

| Capability | Mode | Notes |
|---|---|---|
| `list_objects` | BATCH / paginated | Walk a bucket/prefix, emit object metadata. Honours `start_after`, `max_keys`, `max_events`. Not resumable. |
| `sync_objects` | BATCH / paginated | **Resumable** incremental listing: emits objects with `LastModified` after the persisted watermark; checkpoints `{continuation_token, last_modified}` per page (the postgres-cdc cursor pattern). The batch ingestion lane. |
| `get_object` | REQUEST_RESPONSE | Fetch a single object's body (base64, size-capped by `max_bytes`, default 1 MiB) + metadata by `key`. |

`discover` returns a static catalog describing the configured
bucket/prefix (the contract's `discover(config)` has no run context, so no
live probe — a bucket walk belongs on `list_objects`).

## Configuration

Non-secret (`values`):

| Field | Required | Default | Description |
|---|---|---|---|
| `region` | yes | — | AWS region, e.g. `eu-west-2`. |
| `bucket` | yes | — | Target bucket name. |
| `prefix` | no | `""` | Key prefix to scope listing, e.g. `ingest/`. |
| `role_arn` | no | `""` | IAM role to assume. Omit to use base creds directly. |
| `role_session_name` | no | `cf-s3-connector` | `RoleSessionName` on `sts:AssumeRole`. |
| `endpoint_url` | no | `""` | Override S3/STS endpoint (MinIO/LocalStack). |
| `max_keys` | no | `1000` | Objects per `ListObjectsV2` page (1–1000). |

Secrets (`secret_refs`, Vault KV):

| Field | Required | Description |
|---|---|---|
| `access_key_id` | yes | Base access key used to call `sts:AssumeRole` (or directly when `role_arn` is unset). |
| `secret_access_key` | yes | Base secret access key. |
| `external_id` | no | External ID presented on `AssumeRole` when the role's trust policy requires it. |
| `session_token` | no | Base session token, for pre-vended temporary credentials. |

## Auth model

1. Resolve base credentials (`access_key_id` + `secret_access_key`, optionally
   `session_token`) from Vault.
2. If `role_arn` is set → `sts:AssumeRole(RoleArn, RoleSessionName, ExternalId?)`
   using the base creds → short-lived STS credentials.
3. Use those credentials for every S3 call.

No AWS credential is ever stored in the connection config — only Vault
references. The external ID is likewise Vault-held.

## Error taxonomy

AWS/botocore error codes map onto the SDK taxonomy (ADR-0003):

| AWS code | SDK error | Runtime |
|---|---|---|
| `Throttling*`, `SlowDown`, `RequestLimitExceeded` | `RateLimitedError` | retry |
| `RequestTimeout`, `InternalError`, `ServiceUnavailable`, 5xx, endpoint errors | `TransientTargetError` | retry |
| `AccessDenied*`, `InvalidClientTokenId`, `ExpiredToken*`, `SignatureDoesNotMatch` | `AuthError` | DLQ |
| `NoSuchBucket`, `NoSuchKey` | `NotFoundError` | DLQ |
| everything else | `TerminalError` | DLQ |

## Testing

All AWS I/O flows through the injectable `AwsBackend` Protocol; unit tests
inject a `FakeAwsBackend` and never touch AWS. See `tests/test_connector.py`.

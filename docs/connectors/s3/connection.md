# S3 connection: config, secrets, and auth

A "connection" is a stored binding of `(tenant, connector, config, secret refs)`.
For S3, the config carries the target (region/bucket/prefix + optional role) and
the secret refs are **Vault pointers** — no AWS key is ever stored inline.

Manifest source: [`connectors/s3/src/cf_connector_s3/connector.py`](../../../connectors/s3/src/cf_connector_s3/connector.py)
(`spec()` → `config_schema`).

## Config fields (non-secret, `config.values`)

| Field | Required | Default | Description |
|---|---|---|---|
| `region` | yes | — | AWS region, e.g. `eu-west-2`. |
| `bucket` | yes | — | Target S3 bucket name. |
| `prefix` | no | `""` | Key prefix to scope listing, e.g. `ingest/`. |
| `role_arn` | no | `""` | IAM role to assume, e.g. `arn:aws:iam::<acct>:role/platform-s3-readonly`. Omit to use the base credentials directly. |
| `role_session_name` | no | `cf-s3-connector` | `RoleSessionName` used on `sts:AssumeRole`. |
| `endpoint_url` | no | `""` | Override the S3/STS endpoint (MinIO / LocalStack). Empty ⇒ real AWS. |
| `max_keys` | no | `1000` | Objects requested per `ListObjectsV2` page (1–1000). |

## Secret fields (`config.secret_refs`, Vault KV)

Each is declared `type: "secret"` in the manifest, so the console/control plane
writes the raw value to Vault and stores only a `vault://` reference.

| Field | Required | Description |
|---|---|---|
| `access_key_id` | yes | Base AWS access key id. Used to call `sts:AssumeRole`, or directly when `role_arn` is unset. |
| `secret_access_key` | yes | Base AWS secret access key. |
| `external_id` | no | External ID presented on `sts:AssumeRole` when the role's trust policy requires it. |
| `session_token` | no | Base session token, for pre-vended temporary credentials. |

`validate(config)` enforces: `region` and `bucket` present, `prefix` a string,
`role_arn` (if set) starts with `arn:aws:iam::`, `max_keys` an integer in
`1..1000`, and that `access_key_id` + `secret_access_key` are supplied as
**secret refs** (never inline).

## Vault reference shape

The control plane writes credentials to the canonical path
(`docs/connectors/connector_credentials.md`):

```
vault://secret/data/tenants/<tenant>/connectors/aws-s3/<connection>#<field>
```

For example, `access_key_id` for connection `orders-ro` in tenant `dev`:

```
vault://secret/data/tenants/dev/connectors/aws-s3/orders-ro#access_key_id
```

In the local stack, Vault runs with the dev token `cf-dev-token`; connector
credentials are seeded from `deploy/local/fixtures/vault-secrets.local.env` (see
`deploy/local/README.md`) — **never** put them in `deploy/local/.env`.

> Security note: `docs/connectors/Credentials/s3_connectors.md` currently contains a **real-looking
> access key and secret** for the reference bucket. Treat those as compromised
> and rotate them; do not copy live secrets into docs or `.env`. This file uses
> placeholders only.

## Auth model — STS AssumeRole

The connector resolves credentials **per run** (`_effective_credentials`), so the
backend holds no long-lived client:

1. Resolve base credentials from Vault: `access_key_id`, `secret_access_key`,
   and optionally `session_token`.
2. If `role_arn` is set → call
   `sts:AssumeRole(RoleArn, RoleSessionName, ExternalId?)` using the base creds
   → short-lived STS credentials.
3. Use those credentials for **every** S3 call. With no `role_arn`, the base
   creds are used directly (e.g. a pre-vended session).

```
runtime-worker injects RunContext (SecretResolver, CheckpointHandle)
  ▼
S3Connector._effective_credentials()   (connector.py:621)
  │  resolve access_key_id / secret_access_key [/ session_token] from Vault
  ▼
role_arn set?
  ├── no  ──▶ use base creds directly for every S3 call
  └── yes ──▶ backend.assume_role → sts:AssumeRole(RoleArn, RoleSessionName, ExternalId?)
                ▼
             short-lived STS creds ──▶ list_objects_v2 / get_object / head_bucket
```

The base keys only need permission to `sts:AssumeRole` the target role; the role
holds the actual S3 read permissions. Omitting `role_arn` typically surfaces as
`AccessDenied` on the first `ListBucket` (see `docs/connectors/connector_credentials.md`).

## Registering a connection

### A. Via northbound-rest (`/v1/connections`)

This registers a connection directly with the runtime plane's resolver. Body is
`ConnectionCreate` (`services/northbound-rest/src/northbound_rest/schemas.py`):

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'content-type: application/json' \
  -H 'x-cf-principal: dev-admin' \
  -d '{
    "connection_id": "orders-ro",
    "tenant": "dev",
    "connector": "aws-s3",
    "connector_version": "0.1.0",
    "config_values": {
      "region": "eu-west-2",
      "bucket": "my-bucket",
      "prefix": "ingest/",
      "role_arn": "arn:aws:iam::000000000000:role/platform-s3-readonly"
    },
    "secret_refs": {
      "access_key_id":     "vault://secret/data/tenants/dev/connectors/aws-s3/orders-ro#access_key_id",
      "secret_access_key": "vault://secret/data/tenants/dev/connectors/aws-s3/orders-ro#secret_access_key"
    }
  }'
```

Re-posting the same `connection_id` overwrites the spec (idempotent). The
response (`ConnectionOut`) deliberately omits `config_values` and returns only
the sorted `secret_refs` keys, so it is safe to log.

### B. Via the control plane / console

The **New connection** wizard (`docs/connectors/connector_credentials.md`) collects the
config fields and credentials, writes the secrets to Vault for you, and creates
the connector instance. The MCP and control-plane `:execute` paths resolve a
connection this way (`GET /v1/connectors?package_name=aws-s3&tenant_id=<t>`),
which is why those routes need a connection registered through the control plane
rather than only through northbound-rest.

## Reference environment (example values)

The committed reference bucket (redacted secret):

| Field | Example |
|---|---|
| `region` | `eu-west-2` |
| `bucket` | `accenture-bucket-252627-927382858966` |
| `role_arn` | `arn:aws:iam::927382858966:role/platform-s3-readonly` |
| `access_key_id` | `AKIA…` (store in Vault) |
| `secret_access_key` | `••••••` (store in Vault, rotate the leaked one) |

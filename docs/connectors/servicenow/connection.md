# ServiceNow connection: config, secrets, and auth

A connection binds `(tenant, connector, config, secret refs)`. ServiceNow
supports **three** authentication paths, selected by `auth_mode` + `grant_type`;
credentials are always Vault refs, never inline.

Manifest source: [`connectors/servicenow/src/cf_connector_servicenow/connector.py`](../../../connectors/servicenow/src/cf_connector_servicenow/connector.py)
(`spec()` → `config_schema`).

## Config fields (non-secret, `config.values`)

| Field | Required | Default | Description |
|---|---|---|---|
| `instance_url` | yes | — | Instance base URL, e.g. `https://dev12345.service-now.com` (must be `https://`). |
| `auth_mode` | no | `oauth` | `oauth` (token exchange) or `basic` (HTTP Basic, developer instances). |
| `grant_type` | no | `client_credentials` | OAuth grant: `client_credentials` or `password`. Ignored when `auth_mode=basic`. |
| `client_id` | no* | `""` | OAuth application client id. **Required for `auth_mode=oauth`.** |
| `token_url` | no | `""` | OAuth token endpoint. Empty ⇒ `{instance_url}/oauth_token.do`. |
| `username` | no* | `""` | User for the `password` grant or for `basic`. |
| `default_table` | no | `incident` | Table used by `get_record` when the call omits `table`. |
| `page_size` | no | `100` | Records per Table-API page (1–10000). |
| `event_tables` | no | `["incident","em_alert"]` | Source tables accepted on the inbound `ingest_events` lane. |

## Secret fields (`config.secret_refs`, Vault KV)

| Field | Required | Description |
|---|---|---|
| `client_secret` | for `auth_mode=oauth` | OAuth client secret. |
| `password` | for `auth_mode=basic` **and** for `grant_type=password` | User password. |

## The three auth paths

`validate(config)` enforces the right fields per mode; `_auth_headers` builds the
header at run time (after resolving secrets from Vault):

| Mode | Config | Secrets | Header sent |
|---|---|---|---|
| OAuth client-credentials (default) | `auth_mode=oauth`, `grant_type=client_credentials`, `client_id` | `client_secret` | `Authorization: Bearer <token>` |
| OAuth password grant | `auth_mode=oauth`, `grant_type=password`, `client_id`, `username` | `client_secret`, `password` | `Authorization: Bearer <token>` |
| HTTP Basic (developer instances) | `auth_mode=basic`, `username` | `password` | `Authorization: Basic base64(user:pass)` |

### Full path — credential resolution at run time

```
runtime-worker injects RunContext (SecretResolver)
  ▼
ServiceNowConnector._auth_headers()   (connector.py:671)
  │
  ├── auth_mode=basic ──▶ resolve `password` from Vault
  │                        Authorization: Basic base64(username:password)
  │
  └── auth_mode=oauth ──▶ _access_token()  (connector.py:691)
         POST {instance}/oauth_token.do
              grant_type / client_id / client_secret  [+ username, password for the password grant]
         ▼
      access_token ──▶ Authorization: Bearer <token>
  ▼
every Table-API call:  GET {instance}/api/now/table/{table}
```

The connector performs the OAuth token exchange itself against `token_url`
(default `{instance_url}/oauth_token.do`), posting
`grant_type`/`client_id`/`client_secret` (+ `username`/`password` for the
password grant), then sends the Bearer token on every Table-API call. This keeps
the local dev loop self-contained (mirrors S3's self-service STS assume).

> The inbound `ingest_events` lane needs **no outbound credentials** — the
> payload already arrived from the instance, so `execute` skips the token
> exchange for it. See [events.md](./events.md).

## Vault reference shape

```
vault://secret/data/tenants/<tenant>/connectors/servicenow/<connection>#<field>
```

Example for `client_secret`, connection `itsm-prod`, tenant `dev`:

```
vault://secret/data/tenants/dev/connectors/servicenow/itsm-prod#client_secret
```

In the local stack, Vault runs with dev token `cf-dev-token`; connector
credentials are seeded from `deploy/local/fixtures/vault-secrets.local.env`, not
`deploy/local/.env`.

## Registering a connection

### OAuth (client-credentials) via northbound-rest

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{
    "connection_id": "itsm-prod",
    "tenant": "dev",
    "connector": "servicenow",
    "connector_version": "0.3.0",
    "config_values": {
      "instance_url": "https://dev12345.service-now.com",
      "auth_mode": "oauth",
      "grant_type": "client_credentials",
      "client_id": "b1c2...",
      "default_table": "incident",
      "page_size": 100
    },
    "secret_refs": {
      "client_secret": "vault://secret/data/tenants/dev/connectors/servicenow/itsm-prod#client_secret"
    }
  }'
```

### HTTP Basic (developer instance)

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{
    "connection_id": "dev-instance",
    "tenant": "dev",
    "connector": "servicenow",
    "connector_version": "0.3.0",
    "config_values": {
      "instance_url": "https://dev12345.service-now.com",
      "auth_mode": "basic",
      "username": "admin"
    },
    "secret_refs": {
      "password": "vault://secret/data/tenants/dev/connectors/servicenow/dev-instance#password"
    }
  }'
```

### Via the control plane / console

The **New connection** wizard collects the config + credentials, writes secrets
to Vault, and creates the connector instance. The MCP and control-plane
`:execute` paths resolve the connection this way
(`GET /v1/connectors?package_name=servicenow&tenant_id=<t>`). See
[`docs/connectors/connector_credentials.md`](../connector_credentials.md) — note it lists
`client_id` as the field most often forgotten (the default `auth_mode=oauth`
cannot authenticate without it).

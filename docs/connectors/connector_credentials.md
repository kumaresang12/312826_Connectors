# Connector Connection Credentials

What you must have in hand before creating a connection, per connector, organised
by the auth model recorded in [`connector-landscape-map.md`](./connector-landscape-map.md).

Field names, requiredness, and defaults are read from each connector's manifest
(`connectors/<pkg>/src/<pkg>/connector.py`), so this is what the console will
actually ask for rather than what the vendor's docs suggest.

## Two kinds of field

Connections carry two different things, and the console treats them differently:

- **config** — non-secret settings (URLs, tenant ids, regions). These live in the
  connection's JSON config in plain text.
- **credential** — declared `type: "secret"` in the manifest. These are **never**
  stored in the connection. They are written to Vault, and the config holds only a
  `vault://` reference that the runtime resolves per run.

"Required: conditional" means the manifest marks the field optional because
another field decides whether it is needed — `servicenow` needs `client_secret`
or `password` depending on `auth_mode`, and `mft` needs `password` or
`private_key` depending on `auth_method`. Marked `*` in the quick reference.

## How to supply credentials

In the **New connection** wizard, the Credentials section offers two modes:

1. **Store for me** (default) — paste the raw credential. The control plane writes
   it to Vault and puts the resulting reference in the config. You never touch
   Vault directly.
2. **Use a reference** — supply a `vault://` URI you manage yourself. This is also
   the automatic fallback when the deployment gives the control plane no Vault
   write token.

Either way the reference lands in the canonical shape:

```
vault://secret/data/tenants/<tenant>/connectors/<package>/<connection>#<field>
```

To change a credential later, use **Update credentials** on the connection detail
page. Re-storing writes to the same path, so the existing reference keeps working;
if the connection's config points somewhere else, the card repoints it for you.

### Four things that trip people up

- **The connection name must be lowercase and start with a letter** — 3–64 chars
  of `a-z`, `0-9`, `-`, `_`, ending in a letter or digit. It becomes part of the
  Vault path, so the wizard blocks an invalid name before writing anything and
  offers a slugified suggestion instead.
- **Optional config fields are not prefilled.** The JSON box starts with required
  fields only; use the **add** button beside a field in the reference table to
  insert it. This is how you set `role_arn`, which is optional in the manifest but
  usually necessary in practice.
- **Credential fields are masked**, so a wrong paste is invisible. The wizard shows
  a character count and warns when two credential fields hold the same value —
  worth heeding, because pasting an AWS access key id into both fields produces a
  `SignatureDoesNotMatch` that looks nothing like a paste error.
- **A missing optional field usually fails at run time, not at save time.** An
  absent `role_arn` yields `AccessDenied` on the first real call.

## Quick reference

`*` marks a conditional credential — needed only in certain modes (see the
connector's own section below).

**Required config** is what the manifest enforces: leave one out and the
connection will not save. **Also needed in practice** is the more important
column — fields the manifest accepts as optional, so the connection saves and
looks healthy, but which a real deployment almost always needs. These fail at
first run rather than at save time, and the resulting error rarely names the
missing field. `role_arn` is the canonical example: omit it and S3 saves cleanly,
then returns `AccessDenied` on the first `ListBucket`.

| Connector | Auth model | Credentials (secrets) | Required config | Also needed in practice |
|---|---|---|---|---|
| `aws-compute` | AWS STS | `access_key_id`, `secret_access_key`, `external_id`*, `session_token`* | `region` | `role_arn` — base keys hold only `sts:AssumeRole` |
| `aws-cost` | AWS STS | `access_key_id`, `secret_access_key`, `external_id`*, `session_token`* | — | `role_arn` — base keys hold only `sts:AssumeRole` |
| `aws-workspaces` | AWS STS | `access_key_id`, `secret_access_key`, `external_id`*, `session_token`* | `region` | `role_arn` — base keys hold only `sts:AssumeRole` |
| `backup` | API key | `api_key` | `base_url` | — |
| `confluence` | Token (email + token, Basic) | `api_token` | `base_url`, `email` | — |
| `email-smtp` | User / password | `password` | `host`, `username`, `from_address` | — |
| `entra-id` | OAuth2 cc | `client_secret` | `tenant_id`, `client_id` | — |
| `firewall` | API key | `api_key` | `base_url` | — |
| `genesys` | OAuth2 cc | `client_secret` | `client_id` | `api_base_url` + `login_base_url` for any region other than US East |
| `github` | Token | `token`* | `owner`, `repo` | `token` — anonymous access reaches public repos only |
| `intune` | OAuth2 cc | `client_secret` | `tenant_id`, `client_id` | — |
| `jde` | User / password | `password` | `base_url`, `username` | — |
| `log-pipeline` | API key | `api_key` | `base_url` | — |
| `mdm` | OAuth2 cc | `client_secret` | `base_url`, `token_url`, `client_id` | `scope` — if the vendor's token endpoint demands one |
| `mft` | SFTP key or password | `password`*, `private_key`* | `host`, `username` | `auth_method` + the matching credential |
| `microsoft-teams` | OAuth2 cc | `client_secret` | `tenant_id`, `client_id` | — |
| `monitoring-apm` | API key ×2 | `api_key`, `app_key`* | `base_url` | `app_key`; for Datadog also `api_key_header=DD-API-KEY` and an empty `api_key_prefix` |
| `mssql` | User / password | `password` | `host`, `database`, `username` | — |
| `mulesoft` | OAuth2 cc | `client_secret` | `client_id` | — |
| `nac-swg` | API key | `api_key` | `base_url` | — |
| `network-controller` | API key | `api_key` | `base_url` | — |
| `oracle` | User / password | `password` | `host`, `service_name`, `username` | — |
| `pki-acme` | API key | `api_key` | `base_url` | — |
| `postgres-cdc` | Vault dynamic | `password` | `host`, `database`, `user`, `slot_name`, `publication` | — |
| `rpa` | OAuth2 cc | `client_secret` | `base_url`, `token_url`, `client_id` | `scope` — if the vendor's token endpoint demands one |
| `s3` | AWS STS | `access_key_id`, `secret_access_key`, `external_id`*, `session_token`* | `region`, `bucket` | `role_arn` — base keys hold only `sts:AssumeRole` |
| `salesforce-orders` | OAuth2 bearer (broker-minted) | `token` | `base_url` | — |
| `sap` | User / password | `password` | `base_url`, `service_path`, `username` | `sap_client` — on any system with more than one mandant |
| `sap-pi` | User / password | `password` | `base_url`, `username` | — |
| `servicenow` | OAuth2 cc / basic | `client_secret`*, `password`* | `instance_url` | `client_id` — the default `auth_mode=oauth` cannot authenticate without it |
| `sharepoint` | OAuth2 cc | `client_secret` | `tenant_id`, `client_id` | — |
| `slack` | Token | `bot_token` | — | — |
| `software-dist` | API key | `api_key` | `base_url` | — |
| `terraform` | API key | `api_key` | `base_url` | `workspaces_path` — Terraform Cloud nests workspaces under the org |
| `tidal-scheduler` | User / password | `password` | `base_url`, `username` | — |

## OAuth2 client-credentials

Provision an app registration / OAuth client on the target system and grant it
least-privilege scopes. You supply the client id as config and the client secret
as a credential; the connector performs the token exchange itself.

`salesforce-orders` is the exception in this group — it holds no client id/secret
pair. It takes an already-minted bearer `token`, produced per run by the auth
broker's client-credentials grant.

### `entra-id`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `tenant_id` | config | yes |  | Entra (Azure AD) tenant id — a GUID or a verified domain, e.g. contoso.onmicrosoft.com. |
| `client_id` | config | yes |  | Entra app registration (application) id. |
| `login_base_url` | config | no | `https://login.microsoftonline.com` | Entra login (token) base URL. |
| `client_secret` | **credential** | yes | | Entra app client secret. |

### `intune`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `tenant_id` | config | yes |  | Entra (Azure AD) tenant id — a GUID or verified domain, e.g. contoso.onmicrosoft.com. |
| `client_id` | config | yes |  | Entra app registration (application) id. |
| `login_base_url` | config | no | `https://login.microsoftonline.com` | Entra login (token) base URL. |
| `client_secret` | **credential** | yes | | Entra app client secret. |

### `sharepoint`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `tenant_id` | config | yes |  | Entra (Azure AD) tenant id — a GUID or a verified domain, e.g. contoso.onmicrosoft.com. |
| `client_id` | config | yes |  | Entra app registration (application) id. |
| `login_base_url` | config | no | `https://login.microsoftonline.com` | Entra login (token) base URL. |
| `client_secret` | **credential** | yes | | Entra app client secret. |

### `microsoft-teams`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `tenant_id` | config | yes |  | Entra (Azure AD) tenant id — a GUID or a verified domain, e.g. contoso.onmicrosoft.com. |
| `client_id` | config | yes |  | Entra app registration (application) id. |
| `login_base_url` | config | no | `https://login.microsoftonline.com` | Entra login (token) base URL. |
| `client_secret` | **credential** | yes | | Entra app client secret. |

### `genesys`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `client_id` | config | yes |  | Genesys OAuth client (client-credentials) id. |
| `login_base_url` | config | no | `https://login.mypurecloud.com` | Genesys login (token) base URL for your region, e.g. https://login.mypurecloud.de. |
| `client_secret` | **credential** | yes | | Genesys OAuth client secret. |

### `mdm`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | MDM management API base URL. |
| `token_url` | config | yes |  | OAuth2 token endpoint (client-credentials). |
| `client_id` | config | yes |  | OAuth client id. |
| `scope` | config | no |  | Optional OAuth scope requested at the token endpoint. |
| `client_secret` | **credential** | yes | | OAuth client secret. |

### `mulesoft`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `client_id` | config | yes |  | Anypoint connected-app client id. |
| `token_url` | config | no | `https://anypoint.mulesoft.com/accounts/api/v2/oauth2/token` | Connected-app client-credentials token URL. |
| `client_secret` | **credential** | yes | | Anypoint connected-app client secret. |

### `rpa`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | RPA management API base URL. |
| `token_url` | config | yes |  | OAuth2 token endpoint (client-credentials). |
| `client_id` | config | yes |  | OAuth client id. |
| `scope` | config | no |  | Optional OAuth scope requested at the token endpoint. |
| `client_secret` | **credential** | yes | | OAuth client secret. |

### `salesforce-orders`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Salesforce base URL, e.g. https://acme.my.salesforce.com |
| `token` | **credential** | yes | | OAuth bearer access token, minted per-run by the Phase 10 auth broker via the client-credentials grant. |

### `servicenow`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `instance_url` | config | yes |  | ServiceNow instance base URL, e.g. https://dev12345.service-now.com. |
| `auth_mode` | config | no | `oauth` | Authentication strategy: 'oauth' (default, OAuth2 token exchange) or 'basic' (HTTP Basic with username + password secret — for developer instances). |
| `token_url` | config | no |  | OAuth token endpoint. Empty ⇒ {instance_url}/oauth_token.do. |
| `grant_type` | config | no | `client_credentials` | OAuth grant: 'client_credentials' (default) or 'password' (requires username + password secret). Ignored when auth_mode=basic. |
| `client_id` | config | no |  | OAuth application client id (oauth mode). |
| `username` | config | no |  | User for the password grant or for basic auth. |
| `client_secret` | **credential** | conditional | | OAuth client secret. Required for auth_mode=oauth. |
| `password` | **credential** | conditional | | User password. Required for auth_mode=basic and for grant_type=password. |

## API key in a configurable header

Issue a read/ops-scoped API key. Header name and value prefix are configurable, so the same connector fits vendors with different conventions.

### `backup`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Backup management API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | Backup API key / token. |

### `firewall`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Firewall management API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | Firewall management API key / token. |

### `log-pipeline`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Log-store query API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | Log-store API key / token. |

### `monitoring-apm`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | APM API base URL, e.g. https://api.datadoghq.com/api/v1. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `app_key_header` | config | no | `DD-APPLICATION-KEY` | Header the optional app_key is sent in. |
| `api_key` | **credential** | yes | | Primary API key. |
| `app_key` | **credential** | conditional | | Optional secondary app key for dual-key APIs. |

### `nac-swg`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | NAC / SWG management API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | NAC / SWG API key / token. |

### `network-controller`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Network controller API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | Network controller API key / token. |

### `pki-acme`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | CA management API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | CA API key / token. |

### `software-dist`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Software-distribution management API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | Distribution API key / token. |

### `terraform`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | IaC control API base URL. |
| `api_key_header` | config | no | `Authorization` | Header the api_key is sent in. |
| `api_key_prefix` | config | no | `Bearer ` | Prefix prepended to the api_key value (e.g. 'Bearer '). |
| `api_key` | **credential** | yes | | IaC control API token. |

## AWS STS assume-role

Create an IAM user whose only permission is `sts:AssumeRole` on the target role, and grant the real permissions to that role. The base keys are credentials; the role ARN is config.

### `aws-compute`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `region` | config | yes |  | AWS region, e.g. eu-west-2. |
| `role_arn` | config | no |  | IAM role to assume for access, e.g. arn:aws:iam::<acct>:role/platform-ec2-readonly. Omit to use the base credentials directly. |
| `role_session_name` | config | no | `cf-aws-compute-connector` | RoleSessionName used on sts:AssumeRole. |
| `access_key_id` | **credential** | yes | | Base AWS access key id. Used to call sts:AssumeRole, or directly when role_arn is unset. |
| `secret_access_key` | **credential** | yes | | Base AWS secret access key. |
| `external_id` | **credential** | conditional | | External ID presented on sts:AssumeRole when the role's trust policy requires it. |
| `session_token` | **credential** | conditional | | Optional base session token, for pre-vended temporary credentials. |

### `aws-cost`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `role_arn` | config | no |  | IAM role to assume, e.g. arn:aws:iam::<acct>:role/platform-cost-readonly. Omit to use the base credentials directly. |
| `role_session_name` | config | no | `cf-aws-cost-connector` | RoleSessionName used on sts:AssumeRole. |
| `access_key_id` | **credential** | yes | | Base AWS access key id. Used to call sts:AssumeRole, or directly when role_arn is unset. |
| `secret_access_key` | **credential** | yes | | Base AWS secret access key. |
| `external_id` | **credential** | conditional | | External ID presented on sts:AssumeRole when the role's trust policy requires it. |
| `session_token` | **credential** | conditional | | Optional base session token, for pre-vended temporary credentials. |

### `aws-workspaces`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `region` | config | yes |  | AWS region, e.g. eu-west-2. |
| `role_arn` | config | no |  | IAM role to assume, e.g. arn:aws:iam::<acct>:role/platform-workspaces-ops. Omit to use the base credentials directly. |
| `role_session_name` | config | no | `cf-aws-workspaces-connector` | RoleSessionName used on sts:AssumeRole. |
| `access_key_id` | **credential** | yes | | Base AWS access key id. Used to call sts:AssumeRole, or directly when role_arn is unset. |
| `secret_access_key` | **credential** | yes | | Base AWS secret access key. |
| `external_id` | **credential** | conditional | | External ID presented on sts:AssumeRole when the role's trust policy requires it. |
| `session_token` | **credential** | conditional | | Optional base session token, for pre-vended temporary credentials. |

### `s3`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `region` | config | yes |  | AWS region, e.g. eu-west-2. |
| `bucket` | config | yes |  | Target S3 bucket name. |
| `role_arn` | config | no |  | IAM role to assume for access, e.g. arn:aws:iam::<acct>:role/platform-s3-readonly. Omit to use the base credentials directly. |
| `role_session_name` | config | no | `cf-s3-connector` | RoleSessionName used on sts:AssumeRole. |
| `access_key_id` | **credential** | yes | | Base AWS access key id. Used to call sts:AssumeRole, or directly when role_arn is unset. |
| `secret_access_key` | **credential** | yes | | Base AWS secret access key. |
| `external_id` | **credential** | conditional | | External ID presented on sts:AssumeRole when the role's trust policy requires it. |
| `session_token` | **credential** | conditional | | Optional base session token, for pre-vended temporary credentials. |

## Username / password against a technical account

Request a named service account from the system owner. The username is config, the password is a credential.

### `sap`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | SAP Gateway base URL, e.g. https://sap.example.com. |
| `service_path` | config | yes |  | OData service path, e.g. /sap/opu/odata/sap/API_BUSINESS_PARTNER. |
| `username` | config | yes |  | SAP technical/communication user. |
| `sap_client` | config | no |  | Optional sap-client (mandant), sent as sap-client. |
| `password` | **credential** | yes | | SAP user password. |

### `sap-pi`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | PI/PO domain base URL, e.g. https://po.example.com. |
| `username` | config | yes |  | PI/PO technical/monitoring user. |
| `password` | **credential** | yes | | PI/PO user password. |

### `jde`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | AIS server base URL, e.g. https://ais.example.com. |
| `username` | config | yes |  | AIS/EnterpriseOne technical user. |
| `device_name` | config | no | `cf-connector` | Device name presented on tokenrequest. |
| `password` | **credential** | yes | | AIS/EnterpriseOne password. |

### `tidal-scheduler`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Scheduler REST API base URL. |
| `username` | config | yes |  | HTTP Basic username (service account). |
| `password` | **credential** | yes | | HTTP Basic password. |

### `mssql`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `host` | config | yes |  | SQL Server hostname. |
| `database` | config | yes |  | Database name. |
| `username` | config | yes |  | SQL login (least-privilege, read-only). |
| `encrypt` | config | no | `True` | Whether to encrypt the connection (default true). |
| `password` | **credential** | yes | | SQL login password. |

### `oracle`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `host` | config | yes |  | Oracle listener hostname. |
| `service_name` | config | yes |  | Oracle service name (or PDB). |
| `username` | config | yes |  | Oracle schema login (least-privilege, read-only). |
| `password` | **credential** | yes | | Oracle schema password. |

### `email-smtp`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `host` | config | yes |  | SMTP server hostname, e.g. smtp.acme.io. |
| `username` | config | yes |  | SMTP auth username (often the from address). |
| `from_address` | config | yes |  | Default envelope/from address for send_email. |
| `use_tls` | config | no | `True` | Upgrade the connection with STARTTLS. |
| `use_ssl` | config | no | `False` | Use implicit TLS (SMTPS) instead of STARTTLS. |
| `password` | **credential** | yes | | SMTP auth password. |

## Long-lived token

Mint a token scoped to the least privilege that satisfies the capabilities you
intend to run. `github` sends it as a bearer PAT and `slack` as a bot token, but
`confluence` pairs its API token with the `email` config field and sends the two
as HTTP Basic — so for Confluence the token alone is not enough.

### `github`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `owner` | config | yes |  | Repository owner (user or organisation). |
| `repo` | config | yes |  | Repository name. |
| `token` | **credential** | conditional | | Fine-grained personal access token with read-only Issues + Contents scope. Optional: omit to read public repos unauthenticated (subject to GitHub's low anonymous rate limit). |

### `slack`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `bot_token` | **credential** | yes | | Slack bot token xoxb-…. |

### `confluence`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `base_url` | config | yes |  | Confluence Cloud site base URL WITHOUT the /wiki suffix, e.g. https://your-domain.atlassian.net. |
| `email` | config | yes |  | Atlassian account email paired with the API token for Basic auth. |
| `api_token` | **credential** | yes | | Confluence Cloud API token. |

## SFTP key-pair or password

Either works; `auth_method` selects which credential is read.

### `mft`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `host` | config | yes |  | SFTP server hostname. |
| `username` | config | yes |  | SFTP username (service account). |
| `auth_method` | config | no | `password` | 'password' or 'key' (selects which secret is used). |
| `password` | **credential** | conditional | | SFTP password (used when auth_method=password). |
| `private_key` | **credential** | conditional | | SFTP private key PEM (used when auth_method=key). |

## Vault dynamic credentials

The credential is leased from Vault per run rather than stored, so there is no long-lived password to rotate.

### `postgres-cdc`

| Field | Kind | Required | Default | What to supply |
|---|---|---|---|---|
| `host` | config | yes |  | Postgres host, e.g. 'db.internal'. |
| `database` | config | yes |  | Logical database name. |
| `user` | config | yes |  | Replication user (must have REPLICATION role). |
| `slot_name` | config | yes |  | Existing logical replication slot (pgoutput). |
| `publication` | config | yes |  | Existing publication scoping the streams. |
| `password` | **credential** | yes | | Replication password. Minted per-run by the Phase 10 auth broker via Vault's dynamic database engine; the connector never sees a static password. |

## Notes on specific connectors

**`servicenow`** is the only connector with a mode switch across auth families.
With `auth_mode=oauth` (the default) you need `client_id` + `client_secret`; with
`auth_mode=basic` you need `username` + `password`. The `grant_type=password`
variant needs all four. Note the landscape flags that SSO-enabled instances
disable basic auth, so OAuth is the realistic path there.

**The AWS four** (`aws-compute`, `aws-cost`, `aws-workspaces`, `s3`) take base keys
*and* a role. The base IAM user should hold nothing but `sts:AssumeRole`; the
actual permissions belong to the role named in `role_arn`. With `role_arn` unset
the base keys are used directly against the service — a fallback, not the intent.
Add `external_id` only if the role's trust policy demands it, and `session_token`
only when the base credentials are already temporary.

**`monitoring-apm`** is the only two-key connector, and its defaults are generic
bearer auth rather than any one vendor's. Against Datadog that combination will
not authenticate: Datadog expects the API key in a `DD-API-KEY` header with no
prefix, and requires an application key on top of it for read and management
endpoints such as monitors and metric queries — the API key alone covers
submission only. So a Datadog connection needs four fields beyond `base_url`:

```json
{
  "api_key_header": "DD-API-KEY",
  "api_key_prefix": "",
  "app_key_header": "DD-APPLICATION-KEY"
}
```

plus the `app_key` credential. Only `app_key_header` already defaults correctly.
Point `base_url` at your Datadog site (`https://api.datadoghq.eu/api/v1` for EU1,
`https://api.us3.datadoghq.com/api/v1` for US3, and so on) — the key pair is
site-specific and will not validate against the wrong one.

**`terraform`** builds its URLs as `base_url` + path, so the organisation has to
be baked into one of them. Terraform Cloud lists workspaces at
`/api/v2/organizations/<org>/workspaces`, which means either `base_url` ends in
`/api/v2/organizations/<org>` or, better, `base_url` is `https://app.terraform.io/api/v2`
with `workspaces_path` set to `/organizations/<org>/workspaces` — the second form
keeps `runs_path` pointing at the real `/runs` endpoint.

**`genesys`** defaults to the US East hosts (`api.mypurecloud.com`,
`login.mypurecloud.com`). Every other region has its own pair, so a European or
APAC org must set both `api_base_url` and `login_base_url`; setting only one
produces a token that the API host rejects.

**`postgres-cdc`** is the only connector on the `vault_dynamic` auth profile — the
password is minted per run by the auth broker through Vault's dynamic database
engine, so there is no static credential to rotate. Three things must already
exist on the database before the connection will work: a user holding the
`REPLICATION` role, a logical replication slot (`pgoutput`), and a publication
covering the tables you intend to stream.

**`mft`** reads `password` or `private_key` according to `auth_method`. The private
key is supplied as PEM text, so paste the whole block including its header and
footer lines.

**`github`** is the one connector whose credential is genuinely optional: omit
`token` to read public repositories anonymously, at the anonymous rate limit. Any
private repository, and any useful rate limit, needs a fine-grained PAT with
read-only Issues + Contents scope. Point `base_url` at `…/api/v3` for Enterprise
Server.

**`email-smtp`** is write-only (`send_email`). Transport is chosen by two booleans
that are mutually exclusive in practice: `use_tls` (default on) is STARTTLS on
port 587, `use_ssl` is implicit TLS on port 465. Set one and match the port.

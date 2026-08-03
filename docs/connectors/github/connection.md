# GitHub connection: config, secrets, and auth

A connection binds `(tenant, connector, config, secret refs)`. GitHub is unusual:
**auth is optional** — without a token it reads public repos unauthenticated; with
a fine-grained PAT it gets higher rate limits and private-repo access.

Manifest source: [`connectors/github/src/cf_connector_github/connector.py`](../../../connectors/github/src/cf_connector_github/connector.py)
(`spec()` → `config_schema`).

## Config fields (non-secret, `config.values`)

| Field | Required | Default | Description |
|---|---|---|---|
| `base_url` | no | `https://api.github.com` | Set to a GitHub Enterprise Server URL (`…/api/v3`) for GHE. Must be `https://`. |
| `owner` | yes | — | Repository owner (user or organisation). |
| `repo` | yes | — | Repository name. |

## Secret fields (`config.secret_refs`, Vault KV)

| Field | Required | Description |
|---|---|---|
| `token` | no | Fine-grained PAT with read-only Issues (+ Contents) scope. Omit to read public repos unauthenticated. If a ref *is* declared it must resolve to a non-empty value. |

## Auth model

`_headers` always sends `Accept: application/vnd.github+json`,
`X-GitHub-Api-Version: 2022-11-28`, and a required `User-Agent`. Then:

- **No `token` secret ref** → request goes out unauthenticated. Works for public
  repos, subject to GitHub's low anonymous rate limit. This is what lets the demo
  smoke-test the read path before a real secret exists in Vault.
- **`token` secret ref present** → resolved from Vault and sent as
  `Authorization: Bearer <token>`. Higher limits + private repos.

`validate(config)` checks `base_url` is https and `owner`/`repo` are present; it
does **not** require a token. A resolved-but-empty token raises `AuthError` at
run time.

### Full path — header build at run time

```
runtime-worker injects RunContext (SecretResolver)
  ▼
GitHubConnector._headers()   (connector.py:464)
  │  always: Accept: application/vnd.github+json
  │          X-GitHub-Api-Version: 2022-11-28
  │          User-Agent: connector-framework-github/…
  ▼
token secret ref present?   (_resolve_token, connector.py:477)
  ├── no  ──▶ unauthenticated request  (public repos, low anonymous rate limit)
  └── yes ──▶ resolve from Vault ──▶ Authorization: Bearer <token>
  ▼
every REST call:  GET {base_url}/repos/{owner}/{repo}/...
```

## Vault reference shape

Canonical control-plane path:

```
vault://secret/data/tenants/<tenant>/connectors/github/<connection>#token
```

The package README shows an alternative KV mount shape
(`vault://kv/data/tenants/<tenant>/github#token`); either works as long as the
runtime's Vault resolver can read the path. Create a **fine-grained PAT** scoped
to the target repo(s) with read-only *Issues* (and *Contents* if you later add
file reads), then store it:

```bash
vault kv put secret/tenants/<tenant>/connectors/github/<connection> token=<PAT>
```

In the local stack, Vault runs with dev token `cf-dev-token`; seed connector
credentials from `deploy/local/fixtures/vault-secrets.local.env`, not
`deploy/local/.env`.

## Registering a connection

### Authenticated (private repo)

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{
    "connection_id": "cf-repo",
    "tenant": "dev",
    "connector": "github",
    "connector_version": "0.2.0",
    "config_values": { "owner": "my-org", "repo": "my-repo" },
    "secret_refs": {
      "token": "vault://secret/data/tenants/dev/connectors/github/cf-repo#token"
    }
  }'
```

### Unauthenticated (public repo, no secret)

```bash
curl -s -X POST http://localhost:8081/v1/connections \
  -H 'content-type: application/json' -H 'x-cf-principal: dev-admin' \
  -d '{
    "connection_id": "public-repo",
    "tenant": "dev",
    "connector": "github",
    "connector_version": "0.2.0",
    "config_values": { "owner": "octocat", "repo": "hello-world" },
    "secret_refs": {}
  }'
```

### GitHub Enterprise Server

Set `base_url` to your GHE API root, e.g.
`"base_url": "https://ghe.example.com/api/v3"`.

### Via the control plane / console

The **New connection** wizard writes any credential to Vault and creates the
instance. Per [`docs/connectors/connector_credentials.md`](../connector_credentials.md),
GitHub's `token` is optional — "anonymous access reaches public repos only".

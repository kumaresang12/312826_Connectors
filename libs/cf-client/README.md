# cf-client

Programmatic Python SDK for the connector framework. Configure a connection
once in the console (credentials are stored in Vault as `vault://` refs), then
fetch and execute it from code — the same way PyAirbyte lets you drive a
configured source.

Two execution modes, one API:

| Mode | Transport | Secrets | When to use |
|------|-----------|---------|-------------|
| `remote` (default) | Control-plane REST (`:execute` + run polling) | Never leave the platform; broker-minted per run | Production, untrusted callers, governance/DLP/audit apply |
| `local` | Runs the installed connector plugin in-process | Resolved locally via an injected `SecretResolver` | Trusted dev / notebooks / backfills, live record streaming |

## Install

```bash
pip install cf-client            # remote mode
pip install "cf-client[vault]"   # local mode with a Vault resolver
```

For `local` mode you also install the connector wheel(s) you want to run,
e.g. `pip install cf-connector-servicenow`.

## Usage

### Sync (scripts / notebooks)

```python
from cf_client import Client

cf = Client("http://localhost:8080", token="cfp_...", tenant="dev")

# List what's connected
for c in cf.connections():
    print(c.name, c.connector, c.connector_version)

# Execute a capability and read records
conn = cf.connection("acme-servicenow-dev")
for incident in conn.records("list_incidents", {"limit": 50}):
    print(incident["number"], incident["short_description"])
```

### Async (services)

```python
from cf_client import AsyncClient

cf = AsyncClient("http://localhost:8080", token="cfp_...", tenant="dev")
conn = await cf.connection("acme-servicenow-dev")
result = await conn.execute("list_incidents", {"limit": 50})
if result.ok:
    print(f"{len(result)} records via run {result.run_id}")
```

### Local / in-process

```python
from cf_client import Client
from cf_client.secrets import resolver_from_env

cf = Client(
    "http://localhost:8080",
    token="cfp_...",
    tenant="dev",
    mode="local",
    secrets=resolver_from_env(),  # CF_VAULT_ADDR / CF_VAULT_TOKEN
)
for record in cf.connection("acme-servicenow-dev").stream("list_incidents"):
    print(record)
```

## Errors

All errors derive from `CfClientError`:

- `CfConnectionNotFound` — no connection matched the id/name.
- `CfRemoteError` — control-plane returned non-2xx (carries `status`, `code`).
- `CfExecutionError` — a run finished non-`succeeded` or timed out (carries
  `run_id`, `error_type`, `error_message`, and any partial `records`).
- `CfPluginNotInstalled` — local mode, connector wheel missing.

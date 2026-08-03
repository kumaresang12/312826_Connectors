"""cf-client — programmatic SDK for connections and capability execution.

Configure a connection once in the console (credentials land in Vault as
``vault://`` refs), then drive it from code — either **remotely** through the
control plane (secrets stay on the platform, governance applies) or
**in-process** by running the installed connector plugin directly.

Quick start
-----------
::

    from cf_client import Client

    cf = Client("http://localhost:8080", token="cfp_...", tenant="dev")
    conn = cf.connection("acme-servicenow-dev")
    for record in conn.records("list_incidents", {"limit": 50}):
        print(record)

Async::

    from cf_client import AsyncClient

    cf = AsyncClient("http://localhost:8080", token="cfp_...", tenant="dev")
    conn = await cf.connection("acme-servicenow-dev")
    result = await conn.execute("list_incidents", {"limit": 50})
    print(result.ok, len(result))

Local / in-process (needs the connector wheel installed)::

    from cf_client import Client
    from cf_client.secrets import resolver_from_env

    cf = Client(
        "http://localhost:8080",
        token="cfp_...",
        tenant="dev",
        mode="local",
        secrets=resolver_from_env(),  # reads CF_VAULT_ADDR / CF_VAULT_TOKEN
    )
    for record in cf.connection("acme-servicenow-dev").stream("list_incidents"):
        print(record)
"""

from cf_client._catalog import ConnectionInfo
from cf_client._local import discover_plugins
from cf_client.client import (
    AsyncClient,
    Client,
    Connection,
    Mode,
    SyncConnection,
)
from cf_client.errors import (
    CfClientError,
    CfConnectionNotFound,
    CfExecutionError,
    CfPluginNotInstalled,
    CfRemoteError,
)
from cf_client.result import ExecResult
from cf_client.secrets import (
    InMemorySecretResolver,
    MappingSecretResolver,
    VaultSecretResolver,
    resolver_from_env,
)

__all__ = [
    "AsyncClient",
    "CfClientError",
    "CfConnectionNotFound",
    "CfExecutionError",
    "CfPluginNotInstalled",
    "CfRemoteError",
    "Client",
    "Connection",
    "ConnectionInfo",
    "ExecResult",
    "InMemorySecretResolver",
    "MappingSecretResolver",
    "Mode",
    "SyncConnection",
    "VaultSecretResolver",
    "discover_plugins",
    "resolver_from_env",
]

__version__ = "0.1.0"

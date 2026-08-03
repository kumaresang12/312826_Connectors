"""The public client surface: :class:`AsyncClient` and its sync facade :class:`Client`.

Both wrap the same core (resolve a connection, then execute a capability in
``remote`` or ``local`` mode) and expose the same ergonomic API::

    # async
    cf = AsyncClient("http://localhost:8080", token="cfp_...", tenant="dev")
    conn = await cf.connection("acme-servicenow-dev")
    result = await conn.execute("list_incidents", {"limit": 50})
    for record in result:
        ...

    # sync
    cf = Client("http://localhost:8080", token="cfp_...", tenant="dev")
    for record in cf.connection("acme-servicenow-dev").records("list_incidents"):
        ...
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Literal, TypeVar

import httpx
from cf_sdk import ConnectorPlugin, SecretResolver

from cf_client._catalog import ConnectionInfo, find_connection, list_connections
from cf_client._local import discover_plugins, stream_local
from cf_client._remote import execute_remote
from cf_client.errors import CfClientError
from cf_client.result import ExecResult

Mode = Literal["remote", "local"]

T = TypeVar("T")

#: Header the control plane reads to scope a request to a tenant.
_TENANT_HEADER = "X-Tenant-Id"


class AsyncClient:
    """Async client for fetching connections and executing capabilities.

    Parameters
    ----------
    base_url:
        Control-plane base URL (e.g. ``http://localhost:8080``).
    token:
        Bearer token (a platform PAT ``cfp_...`` or an OIDC access token).
        Optional in header-trust dev mode.
    tenant:
        Tenant id, sent as ``X-Tenant-Id`` and used to scope name lookups.
    mode:
        ``"remote"`` (default) dispatches to the control plane; ``"local"``
        runs the installed connector plugin in-process.
    secrets:
        Secret resolver for ``local`` mode. Defaults to an in-memory resolver
        (resolves nothing) — pass a ``VaultSecretResolver`` for real creds.
    plugins:
        Override the installed-plugin map for ``local`` mode (mainly for
        tests); discovered from entry points when omitted.
    http_factory:
        Advanced/testing seam: returns the ``httpx.AsyncClient`` used for a
        single operation. Defaults to a client bound to ``base_url`` + headers.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        tenant: str | None = None,
        mode: Mode = "remote",
        secrets: SecretResolver | None = None,
        plugins: dict[str, type[ConnectorPlugin]] | None = None,
        timeout: float = 30.0,
        http_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._tenant = tenant
        self._mode: Mode = mode
        self._secrets = secrets
        self._plugins = plugins
        self._timeout = timeout
        self._http_factory = http_factory

    # -- wiring --------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._tenant:
            headers[_TENANT_HEADER] = self._tenant
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _new_http(self) -> httpx.AsyncClient:
        if self._http_factory is not None:
            return self._http_factory()
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers(),
            timeout=self._timeout,
        )

    def _local_plugins(self) -> dict[str, type[ConnectorPlugin]]:
        if self._plugins is None:
            self._plugins = discover_plugins()
        return self._plugins

    # -- discovery -----------------------------------------------------

    async def connections(
        self, *, package: str | None = None, state: str | None = "active"
    ) -> list[ConnectionInfo]:
        """List connection instances visible to this client."""
        async with self._new_http() as http:
            return await list_connections(
                http, tenant=self._tenant, package=package, state=state
            )

    async def resolve(self, ref: str | ConnectionInfo) -> ConnectionInfo:
        """Resolve an id/name (or pass-through a :class:`ConnectionInfo`)."""
        if isinstance(ref, ConnectionInfo):
            return ref
        async with self._new_http() as http:
            return await find_connection(http, ref, tenant=self._tenant)

    async def connection(self, ref: str | ConnectionInfo) -> Connection:
        """Return a bound :class:`Connection` handle for ``ref``."""
        return Connection(self, await self.resolve(ref))

    # -- execution -----------------------------------------------------

    async def execute(
        self,
        ref: str | ConnectionInfo,
        capability: str,
        input: dict[str, Any] | None = None,
        *,
        mode: Mode | None = None,
        idempotency_key: str | None = None,
        poll_interval: float = 1.0,
        timeout: float = 120.0,
        deadline_seconds: int = 300,
    ) -> ExecResult:
        """Execute ``capability`` and return the collected :class:`ExecResult`."""
        info = await self.resolve(ref)
        effective = mode or self._mode
        if effective == "local":
            records = [
                record
                async for record in stream_local(
                    info,
                    capability,
                    input,
                    plugins=self._local_plugins(),
                    secrets=self._secrets,
                    deadline_seconds=deadline_seconds,
                )
            ]
            return ExecResult(status="succeeded", records=records, run_id=None)
        async with self._new_http() as http:
            return await execute_remote(
                http,
                info,
                capability,
                input,
                idempotency_key=idempotency_key,
                poll_interval=poll_interval,
                timeout=timeout,
            )

    async def stream(
        self,
        ref: str | ConnectionInfo,
        capability: str,
        input: dict[str, Any] | None = None,
        *,
        mode: Mode | None = None,
        poll_interval: float = 1.0,
        timeout: float = 120.0,
        deadline_seconds: int = 300,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield records for ``capability``.

        Local mode streams records live as the plugin emits them. Remote mode
        yields the run's records once it reaches a terminal state (the control
        plane buffers the result set on the ``:execute`` path).
        """
        info = await self.resolve(ref)
        effective = mode or self._mode
        if effective == "local":
            async for record in stream_local(
                info,
                capability,
                input,
                plugins=self._local_plugins(),
                secrets=self._secrets,
                deadline_seconds=deadline_seconds,
            ):
                yield record
            return
        result = await self.execute(
            info,
            capability,
            input,
            mode="remote",
            poll_interval=poll_interval,
            timeout=timeout,
        )
        for record in result.records:
            yield record


class Connection:
    """A connection bound to an :class:`AsyncClient` (async execute/stream)."""

    __slots__ = ("_client", "info")

    def __init__(self, client: AsyncClient, info: ConnectionInfo) -> None:
        self._client = client
        self.info = info

    @property
    def id(self) -> str:
        return self.info.id

    @property
    def name(self) -> str:
        return self.info.name

    @property
    def connector(self) -> str:
        return self.info.connector

    async def execute(
        self, capability: str, input: dict[str, Any] | None = None, **kwargs: Any
    ) -> ExecResult:
        return await self._client.execute(self.info, capability, input, **kwargs)

    def stream(
        self, capability: str, input: dict[str, Any] | None = None, **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        return self._client.stream(self.info, capability, input, **kwargs)


# ---------------------------------------------------------------------------
# Sync facade
# ---------------------------------------------------------------------------


def _run(coro: Awaitable[T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)  # type: ignore[arg-type]
    raise CfClientError(
        "the sync Client cannot be used inside a running event loop; "
        "use AsyncClient instead"
    )


async def _collect(agen: AsyncIterator[T]) -> list[T]:
    return [item async for item in agen]


class Client:
    """Blocking convenience facade over :class:`AsyncClient`.

    Every call runs the async core to completion on a private event loop, so
    this must NOT be used from inside a running loop (use ``AsyncClient``
    there). Ideal for scripts, notebooks, and CI.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        tenant: str | None = None,
        mode: Mode = "remote",
        secrets: SecretResolver | None = None,
        plugins: dict[str, type[ConnectorPlugin]] | None = None,
        timeout: float = 30.0,
    ) -> None:
        # Discover local plugins once so repeated calls don't re-scan entry
        # points (each sync call builds a fresh AsyncClient).
        if mode == "local" and plugins is None:
            plugins = discover_plugins()
        self._kwargs: dict[str, Any] = {
            "base_url": base_url,
            "token": token,
            "tenant": tenant,
            "mode": mode,
            "secrets": secrets,
            "plugins": plugins,
            "timeout": timeout,
        }

    def _async(self) -> AsyncClient:
        return AsyncClient(**self._kwargs)

    def connections(
        self, *, package: str | None = None, state: str | None = "active"
    ) -> list[ConnectionInfo]:
        return _run(self._async().connections(package=package, state=state))

    def resolve(self, ref: str | ConnectionInfo) -> ConnectionInfo:
        return _run(self._async().resolve(ref))

    def connection(self, ref: str | ConnectionInfo) -> SyncConnection:
        return SyncConnection(self, self.resolve(ref))

    def execute(
        self,
        ref: str | ConnectionInfo,
        capability: str,
        input: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> ExecResult:
        return _run(self._async().execute(ref, capability, input, **kwargs))

    def stream(
        self,
        ref: str | ConnectionInfo,
        capability: str,
        input: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return _run(_collect(self._async().stream(ref, capability, input, **kwargs)))


class SyncConnection:
    """A connection bound to a sync :class:`Client`."""

    __slots__ = ("_client", "info")

    def __init__(self, client: Client, info: ConnectionInfo) -> None:
        self._client = client
        self.info = info

    @property
    def id(self) -> str:
        return self.info.id

    @property
    def name(self) -> str:
        return self.info.name

    @property
    def connector(self) -> str:
        return self.info.connector

    def execute(
        self, capability: str, input: dict[str, Any] | None = None, **kwargs: Any
    ) -> ExecResult:
        return self._client.execute(self.info, capability, input, **kwargs)

    def stream(
        self, capability: str, input: dict[str, Any] | None = None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        return self._client.stream(self.info, capability, input, **kwargs)

    def records(
        self, capability: str, input: dict[str, Any] | None = None, **kwargs: Any
    ) -> list[dict[str, Any]]:
        """Shorthand for ``execute(...).records``."""
        return self.execute(capability, input, **kwargs).records


__all__ = [
    "AsyncClient",
    "Client",
    "Connection",
    "Mode",
    "SyncConnection",
]

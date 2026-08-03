"""Live ingestion-worker bootstrap (Workstream C, slice C-1b).

Populates the worker's :class:`~ingestion.durable.IngestionRegistry` from real
platform state so A-P1's durable orchestration has something to run:

1. **Discover installed connector plugins** via the ``connector_framework.plugins``
   entry-point group (the same operational boundary as the runtime worker — a
   connector reaches the ingestion worker by being installed in its image).
2. **Fetch active connection instances** from the control-plane API
   (``GET /v1/connectors?state=active``), splitting each instance's ``config``
   into plain values + ``vault://`` secret refs.
3. **Register a corpus per connection** — for every instance whose plugin
   declares ``ConnectorPackage.ingestion`` corpora, group all tenants' bindings
   into one tenant-aware :class:`~ingestion.connector_source.ConnectorSourceProvider`
   per ``(connector, corpus)`` and register it.

Secret resolution is **injectable**. Dev defaults to an in-memory resolver
(so a boot without Vault still succeeds and lists corpora); production hands in
a broker/Vault-backed :class:`~cf_sdk.SecretResolver` — the same seam the
runtime worker uses. No secret is read here: the resolver is handed to each
source and invoked lazily at execute time inside the Temporal activity.
"""

from __future__ import annotations

import importlib.metadata as im
import logging
import os
from dataclasses import dataclass, field
from typing import Any

import httpx
from cf_core import ConnectionConfig, SecretRef
from cf_sdk import ConnectorPlugin, InMemorySecretResolver, SecretResolver

from ingestion.connector_source import DEFAULT_PAGE_SIZE, ConnectorSourceProvider
from ingestion.durable import IngestionRegistry
from ingestion.memory import EnterpriseMemoryPort

log = logging.getLogger(__name__)

#: Entry-point group connector wheels advertise their plugin class in
#: (identical to the runtime worker's ``PluginLoader``).
ENTRY_POINT_GROUP = "connector_framework.plugins"

#: Default control-plane base URL (compose service name / local dev).
DEFAULT_CONTROL_PLANE_URL = "http://control-plane-api:8000"


# ---------------------------------------------------------------------------
# Connection discovery
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    """A control-plane connection instance, split for the runtime contract."""

    #: Control-plane instance id (the UUID the console keys runs by). Runs
    #: report this as their ``instance_id`` so the ingestion run resolves to
    #: the same connection card as the connector's ``:execute`` runs.
    id: str
    tenant: str
    name: str
    connector: str
    connector_version: str
    config_values: dict[str, Any]
    secret_refs: dict[str, str]


def partition_config(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Split ``config`` into (plain values, ``vault://`` secret refs).

    Mirrors the control-plane's own split (``connectors.py::_partition_secret_refs``):
    a string value starting with ``vault://`` is a secret ref; everything else
    is a config value. The runtime executor requires every ``secret_refs`` entry
    to be a ``vault://`` URI.
    """
    values: dict[str, Any] = {}
    refs: dict[str, str] = {}
    for key, value in config.items():
        if isinstance(value, str) and value.startswith("vault://"):
            refs[key] = value
        else:
            values[key] = value
    return values, refs


def _to_connection_info(raw: dict[str, Any]) -> ConnectionInfo:
    values, refs = partition_config(dict(raw.get("config", {})))
    return ConnectionInfo(
        id=str(raw["id"]),
        tenant=str(raw["tenant_id"]),
        name=str(raw["name"]),
        connector=str(raw["package_name"]),
        connector_version=str(raw["package_version"]),
        config_values=values,
        secret_refs=refs,
    )


async def fetch_connections(
    base_url: str,
    *,
    client: httpx.AsyncClient | None = None,
    tenant: str | None = None,
    package: str | None = None,
    state: str | None = "active",
    timeout: float = 10.0,
) -> list[ConnectionInfo]:
    """List connection instances from the control-plane ``GET /v1/connectors``."""
    params: dict[str, str] = {}
    if tenant:
        params["tenant_id"] = tenant
    if package:
        params["package_name"] = package
    if state:
        params["state"] = state

    owns_client = client is None
    http = client or httpx.AsyncClient(
        base_url=base_url, timeout=timeout, headers=control_plane_headers()
    )
    try:
        resp = await http.get("/v1/connectors", params=params)
        resp.raise_for_status()
        rows = resp.json()
    finally:
        if owns_client:
            await http.aclose()

    if not isinstance(rows, list):
        raise ValueError("unexpected /v1/connectors response (expected a list)")
    return [_to_connection_info(r) for r in rows]


# ---------------------------------------------------------------------------
# Plugin discovery
# ---------------------------------------------------------------------------


def discover_plugins(
    *, entry_points: im.EntryPoints | None = None
) -> dict[str, type[ConnectorPlugin]]:
    """Return ``{connector_name -> plugin class}`` from installed entry points.

    A malformed / non-``ConnectorPlugin`` entry point is logged and skipped
    rather than crashing the worker boot — a bad wheel must not take the whole
    ingestion worker down.
    """
    eps = entry_points if entry_points is not None else im.entry_points(
        group=ENTRY_POINT_GROUP
    )
    out: dict[str, type[ConnectorPlugin]] = {}
    for ep in eps:
        try:
            obj = ep.load()
        except Exception as exc:  # one bad wheel must not crash worker boot
            log.warning("failed to load connector plugin %r: %s", ep.name, exc)
            continue
        if isinstance(obj, type) and issubclass(obj, ConnectorPlugin):
            out[ep.name] = obj
        else:
            log.warning(
                "entry point %r did not resolve to a ConnectorPlugin (got %r)",
                ep.name,
                obj,
            )
    return out


# ---------------------------------------------------------------------------
# Registry build
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CorpusRegistration:
    """A registered (connector, corpus) and the tenant connections feeding it."""

    connector: str
    connector_version: str
    corpus: str
    capability: str
    tenants: tuple[str, ...]
    connections: tuple[str, ...]


@dataclass
class _ProviderGroup:
    provider: ConnectorSourceProvider
    spec: Any
    capability: str
    connector_version: str
    tenants: list[str] = field(default_factory=list)
    connections: list[str] = field(default_factory=list)


async def build_registry(
    *,
    memory: EnterpriseMemoryPort,
    connections: list[ConnectionInfo],
    plugins: dict[str, type[ConnectorPlugin]],
    secret_resolver: SecretResolver | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    registry: IngestionRegistry | None = None,
) -> tuple[IngestionRegistry, list[CorpusRegistration]]:
    """Build (or refresh) a populated :class:`IngestionRegistry` from state.

    Groups all connections by ``(connector, corpus)`` so a corpus served by
    multiple tenants ends up in ONE tenant-aware provider (the registry key
    has no tenant). Connections whose connector isn't installed, or whose
    connector declares no ``ingestion`` corpora, are skipped with a log line.

    Pass an existing ``registry`` to **refresh it in place** — each corpus is
    re-``register``ed (overwriting the prior provider/spec), so a periodic
    reconcile picks up newly-created connections without a worker restart.
    Providers hold no cursor state (checkpoints are per-run), so overwriting is
    safe and in-flight runs — which already built their ``Source`` — are
    unaffected.
    """
    registry = registry or IngestionRegistry(memory=memory)
    resolver = secret_resolver or InMemorySecretResolver()
    groups: dict[tuple[str, str], _ProviderGroup] = {}

    for conn in connections:
        plugin_cls = plugins.get(conn.connector)
        if plugin_cls is None:
            log.warning(
                "connection %r references connector %r with no installed plugin; "
                "skipping",
                conn.name,
                conn.connector,
            )
            continue

        pkg = await plugin_cls().spec()
        if not pkg.ingestion:
            continue

        config = ConnectionConfig(
            connector=conn.connector,
            connector_version=conn.connector_version,
            tenant=conn.tenant,
            values=dict(conn.config_values),
            secret_refs={
                k: SecretRef(uri=v) for k, v in conn.secret_refs.items()
            },
        )

        for spec in pkg.ingestion:
            key = (conn.connector, spec.corpus)
            group = groups.get(key)
            if group is None:
                group = _ProviderGroup(
                    provider=ConnectorSourceProvider(
                        connector=conn.connector,
                        connector_version=conn.connector_version,
                        spec=spec,
                        plugin_factory=plugin_cls,
                    ),
                    spec=spec,
                    capability=spec.capability,
                    connector_version=conn.connector_version,
                )
                groups[key] = group
            if conn.tenant in group.tenants:
                log.warning(
                    "tenant %r already has a %s/%s connection (%s); keeping the "
                    "first, ignoring %r",
                    conn.tenant,
                    conn.connector,
                    spec.corpus,
                    group.connections,
                    conn.name,
                )
                continue
            group.provider.bind(
                tenant=conn.tenant,
                connection=conn.name,
                connection_id=conn.id,
                config=config,
                secrets=resolver,
                page_size=page_size,
            )
            group.tenants.append(conn.tenant)
            group.connections.append(conn.name)

    registrations: list[CorpusRegistration] = []
    for (connector, corpus), group in sorted(groups.items()):
        registry.register(
            connector=connector,
            corpus=corpus,
            provider=group.provider,
            spec=group.spec,
        )
        registrations.append(
            CorpusRegistration(
                connector=connector,
                connector_version=group.connector_version,
                corpus=corpus,
                capability=group.capability,
                tenants=tuple(sorted(group.tenants)),
                connections=tuple(group.connections),
            )
        )
    return registry, registrations


def control_plane_url() -> str:
    """Resolve the control-plane base URL from the environment."""
    return os.environ.get("CF_CONTROL_PLANE_URL", DEFAULT_CONTROL_PLANE_URL)


def control_plane_token() -> str | None:
    """Service bearer token for control-plane calls, or ``None`` in dev mode.

    When the control plane runs in Keycloak mode every internal call must
    present a token. The worker is a machine caller, so we inject a
    long-lived platform-admin PAT (``cfp_…``) via ``CF_INGEST_CONTROL_TOKEN``.
    Unset (dev / header-trust mode) → ``None`` and calls go out unauthenticated,
    exactly as before, so this stays backward compatible.
    """
    tok = os.environ.get("CF_INGEST_CONTROL_TOKEN", "").strip()
    return tok or None


def control_plane_headers() -> dict[str, str]:
    """Auth headers for control-plane calls (empty when no token is set)."""
    tok = control_plane_token()
    return {"Authorization": f"Bearer {tok}"} if tok else {}


__all__ = [
    "DEFAULT_CONTROL_PLANE_URL",
    "ENTRY_POINT_GROUP",
    "ConnectionInfo",
    "CorpusRegistration",
    "build_registry",
    "control_plane_headers",
    "control_plane_token",
    "control_plane_url",
    "discover_plugins",
    "fetch_connections",
    "partition_config",
]

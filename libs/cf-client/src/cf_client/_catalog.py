"""Connection discovery against the control-plane API.

Both execution modes resolve a connection the same way: the connection's
config (plain values + ``vault://`` secret refs) lives in the control plane,
so we always fetch it from ``GET /v1/connectors`` (mirroring the ingestion
worker's ``bootstrap.fetch_connections``). Remote mode then dispatches back to
the control plane; local mode resolves the refs itself and runs the plugin.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from cf_client._http import raise_for_status
from cf_client.errors import CfConnectionNotFound


@dataclass(frozen=True, slots=True)
class ConnectionInfo:
    """A control-plane connection instance, split for the runtime contract."""

    id: str
    tenant: str
    name: str
    connector: str
    connector_version: str
    config_values: dict[str, Any]
    secret_refs: dict[str, str]


def partition_config(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Split ``config`` into ``(plain values, vault:// secret refs)``.

    Matches the control plane's own split: a string value starting with
    ``vault://`` is a secret ref; everything else is a config value.
    """
    values: dict[str, Any] = {}
    refs: dict[str, str] = {}
    for key, value in config.items():
        if isinstance(value, str) and value.startswith("vault://"):
            refs[key] = value
        else:
            values[key] = value
    return values, refs


def _to_info(raw: dict[str, Any]) -> ConnectionInfo:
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


async def list_connections(
    http: httpx.AsyncClient,
    *,
    tenant: str | None = None,
    package: str | None = None,
    state: str | None = "active",
) -> list[ConnectionInfo]:
    """List connection instances from ``GET /v1/connectors``."""
    params: dict[str, str] = {}
    if tenant:
        params["tenant_id"] = tenant
    if package:
        params["package_name"] = package
    if state:
        params["state"] = state

    resp = await http.get("/v1/connectors", params=params)
    raise_for_status(resp)
    rows = resp.json()
    if not isinstance(rows, list):
        raise ValueError("unexpected /v1/connectors response (expected a list)")
    return [_to_info(r) for r in rows]


async def get_connection(
    http: httpx.AsyncClient, instance_id: str
) -> ConnectionInfo | None:
    """Fetch one instance by id, or ``None`` on a 404."""
    resp = await http.get(f"/v1/connectors/{instance_id}")
    if resp.status_code == httpx.codes.NOT_FOUND:
        return None
    raise_for_status(resp)
    return _to_info(resp.json())


async def find_connection(
    http: httpx.AsyncClient, ref: str, *, tenant: str | None = None
) -> ConnectionInfo:
    """Resolve ``ref`` (an instance id or a connection name) to a connection.

    Tries a direct id lookup first (cheap, exact), then falls back to
    matching by name across the tenant's instances.
    """
    direct = await get_connection(http, ref)
    if direct is not None:
        return direct
    for conn in await list_connections(http, tenant=tenant, state=None):
        if ref in (conn.name, conn.id):
            return conn
    raise CfConnectionNotFound(ref)


__all__ = [
    "ConnectionInfo",
    "find_connection",
    "get_connection",
    "list_connections",
    "partition_config",
]

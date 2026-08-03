"""In-process execution: run the connector plugin directly in the caller.

This is the PyAirbyte-local analogue: the connector wheel is installed in the
same interpreter, the connection's ``vault://`` refs are resolved by a caller-
supplied :class:`~cf_sdk.SecretResolver`, and ``plugin.execute`` is driven
straight through — no control-plane round trip, records stream live.

It mirrors the runtime worker's executor wiring (``validate -> plan ->
execute``) minus the platform concerns (policy gate, JIT credentials, bounded
buffering, fan-out) that only make sense inside the runtime plane.
"""

from __future__ import annotations

import importlib.metadata as im
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import ConnectionConfig, SecretRef
from cf_sdk import (
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NullSpan,
    RunContext,
    SecretResolver,
)

from cf_client._catalog import ConnectionInfo
from cf_client.errors import CfPluginNotInstalled

log = logging.getLogger(__name__)

#: Entry-point group connector wheels advertise their plugin class in
#: (identical to the runtime + ingestion workers).
ENTRY_POINT_GROUP = "connector_framework.plugins"

DEFAULT_DEADLINE_SECONDS = 300


def discover_plugins(
    *, entry_points: im.EntryPoints | None = None
) -> dict[str, type[ConnectorPlugin]]:
    """Return ``{connector_name -> plugin class}`` from installed entry points.

    A malformed / non-``ConnectorPlugin`` entry point is logged and skipped
    rather than raising — one bad wheel must not break plugin discovery.
    """
    eps = (
        entry_points
        if entry_points is not None
        else im.entry_points(group=ENTRY_POINT_GROUP)
    )
    out: dict[str, type[ConnectorPlugin]] = {}
    for ep in eps:
        try:
            obj = ep.load()
        except Exception as exc:
            log.warning("failed to load connector plugin %r: %s", ep.name, exc)
            continue
        if isinstance(obj, type) and issubclass(obj, ConnectorPlugin):
            out[ep.name] = obj
        else:
            log.warning("entry point %r is not a ConnectorPlugin (got %r)", ep.name, obj)
    return out


def _config_for(info: ConnectionInfo) -> ConnectionConfig:
    return ConnectionConfig(
        connector=info.connector,
        connector_version=info.connector_version,
        tenant=info.tenant,
        values=dict(info.config_values),
        secret_refs={k: SecretRef(uri=v) for k, v in info.secret_refs.items()},
    )


def _context(info: ConnectionInfo, secrets: SecretResolver, deadline_seconds: int) -> RunContext:
    return RunContext(
        run_id=f"cf-client-{uuid.uuid4().hex}",
        tenant=info.tenant,
        trace_id=uuid.uuid4().hex,
        idempotency_key=uuid.uuid4().hex,
        deadline=datetime.now(UTC) + timedelta(seconds=deadline_seconds),
        attempt=1,
        secrets=secrets,
        checkpoint=InMemoryCheckpointHandle(),
        span=NullSpan(),
    )


async def stream_local(
    info: ConnectionInfo,
    capability: str,
    input: dict[str, Any] | None,
    *,
    plugins: dict[str, type[ConnectorPlugin]],
    secrets: SecretResolver | None = None,
    deadline_seconds: int = DEFAULT_DEADLINE_SECONDS,
) -> AsyncIterator[dict[str, Any]]:
    """Run ``capability`` in-process and yield records as the plugin emits them."""
    plugin_cls = plugins.get(info.connector)
    if plugin_cls is None:
        raise CfPluginNotInstalled(info.connector)

    plugin = plugin_cls()
    config = _config_for(info)
    context = _context(info, secrets or InMemorySecretResolver(), deadline_seconds)

    await plugin.validate(config)
    plan = await plugin.plan(config, capability, input or {})
    async for record in plugin.execute(context, config, plan):
        yield record


__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "ENTRY_POINT_GROUP",
    "discover_plugins",
    "stream_local",
]

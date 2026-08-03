"""Shared fixtures for the conformance suite.

Overriding ``conformance_targets`` in a downstream ``conftest.py`` is
how a connector wheel plugs itself into the suite. The default value
here returns the reference echo connector so the platform's own CI
runs the same tests it asks connector authors to pass.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import ConnectionConfig, ExecutionPlan
from cf_sdk import (
    ConnectorPlugin,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NullSpan,
    RunContext,
)

from tests.conformance._fixtures.echo_connector import EchoConnector


@dataclass(frozen=True)
class ConformanceTarget:
    """One (plugin class, sample-config, sample-input, capability) tuple."""

    plugin_cls: type[ConnectorPlugin]
    capability: str
    config_values: dict[str, Any]
    input: dict[str, Any]
    # Optional: a config expected to make ``validate`` raise. Used by
    # ``test_health_truthfulness``. Set to ``None`` to opt out.
    invalid_config_values: dict[str, Any] | None = None

    def build_config(self, tenant: str = "acme") -> ConnectionConfig:
        # ``spec()`` is async but we only need the connector name/version
        # — use the class attribute conventions instead of calling it.
        return ConnectionConfig(
            connector=self._connector_name(),
            connector_version=self._connector_version(),
            tenant=tenant,
            values=dict(self.config_values),
        )

    def build_invalid_config(self, tenant: str = "acme") -> ConnectionConfig | None:
        if self.invalid_config_values is None:
            return None
        return ConnectionConfig(
            connector=self._connector_name(),
            connector_version=self._connector_version(),
            tenant=tenant,
            values=dict(self.invalid_config_values),
        )

    def _connector_name(self) -> str:
        # Prefer an explicit ``plugin_name`` class attribute, else fall
        # back to the lowered class name minus the trailing 'Connector'
        # or 'Plugin' suffix.
        name = getattr(self.plugin_cls, "plugin_name", None)
        if name:
            return str(name)
        raw = self.plugin_cls.__name__
        for suffix in ("Connector", "Plugin"):
            if raw.endswith(suffix):
                raw = raw[: -len(suffix)]
        return raw.lower()

    def _connector_version(self) -> str:
        return str(getattr(self.plugin_cls, "plugin_version", "0.1.0"))


def _default_targets() -> Iterable[ConformanceTarget]:
    yield ConformanceTarget(
        plugin_cls=EchoConnector,
        capability="echo",
        config_values={"alpha": 1, "beta": 2},
        input={},
        invalid_config_values={"_force_invalid": True},
    )


@pytest.fixture(
    params=list(_default_targets()),
    ids=lambda t: t.plugin_cls.__name__,
)
def conformance_target(request: pytest.FixtureRequest) -> ConformanceTarget:
    """Yield one ``ConformanceTarget`` per parametrised connector."""
    return request.param  # type: ignore[no-any-return]


@pytest.fixture
def run_context() -> RunContext:
    """A ready-to-use ``RunContext`` with in-memory runtime services."""
    return RunContext(
        run_id="conformance-run-1",
        tenant="acme",
        trace_id="conformance-trace-1",
        idempotency_key="conformance-idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=1),
        secrets=InMemorySecretResolver(),
        checkpoint=InMemoryCheckpointHandle(),
        span=NullSpan(),
    )


async def execute_all(
    plugin: ConnectorPlugin,
    context: RunContext,
    config: ConnectionConfig,
    plan: ExecutionPlan,
) -> list[dict[str, Any]]:
    """Drain the plugin's ``execute()`` async iterator into a list.

    Kept as a module-level helper (not a fixture) so tests can call it
    twice within the same run \u2014 e.g. to verify idempotency.
    """
    records: list[dict[str, Any]] = []
    async for record in plugin.execute(context, config, plan):
        records.append(record)
    return records

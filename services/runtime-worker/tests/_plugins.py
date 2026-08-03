"""Shared fixtures for runtime-worker tests.

We define a couple of trivial plugins that exercise different code
paths of the executor:

- ``EchoPlugin`` \u2014 succeeds, yielding one record per ``input`` item.
- ``RetryablePlugin`` \u2014 raises ``TransientTargetError`` on execute.
- ``TerminalPlugin`` \u2014 raises ``AuthError`` on execute.
- ``BadValidatePlugin`` \u2014 raises ``ConfigError`` on validate.

Keeping them in one place means each test module doesn't repeat the
five required lifecycle methods.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from cf_core import (
    Capability,
    CapabilityMode,
    Checkpoint,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
)
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorPlugin,
    RunContext,
    TransientTargetError,
)


def _package(name: str) -> ConnectorPackage:
    return ConnectorPackage(
        name=name,
        version="0.1.0",
        display_name=name.title(),
        description=f"Fixture plugin {name!r}.",
        vendor="tests",
        min_sdk_version="0.1.0",
        capabilities=(
            Capability(
                name="run",
                display_name="Run",
                description="Fixture capability.",
                mode=CapabilityMode.REQUEST_RESPONSE,
            ),
        ),
    )


class _FixtureBase(ConnectorPlugin):
    plugin_name: str = "fixture"

    async def spec(self) -> ConnectorPackage:
        return _package(self.plugin_name)

    async def validate(self, config: ConnectionConfig) -> None:
        return None

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {}

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        return ExecutionPlan(plan_id=f"{self.plugin_name}-plan", capability=capability)

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        return Checkpoint(
            plan_id=f"{self.plugin_name}-plan",
            partition_key="0",
            token="",
            records_emitted=0,
            created_at=datetime.now(UTC),
            sequence=0,
        )


class EchoPlugin(_FixtureBase):
    plugin_name = "echo"

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        # Yield one record per input key so tests can vary payload sizes.
        for k, v in sorted(dict(config.values).items()):
            yield {"key": k, "value": v}
        # Also echo the input dict as a final record so empty configs
        # still emit something.
        yield {"input": "done"}


class RetryablePlugin(_FixtureBase):
    plugin_name = "retryable"

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        if False:  # pragma: no cover - never yields
            yield {}
        raise TransientTargetError("target is temporarily unavailable")


class TerminalPlugin(_FixtureBase):
    plugin_name = "terminal"

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        if False:  # pragma: no cover - never yields
            yield {}
        raise AuthError("bad credentials")


class BadValidatePlugin(_FixtureBase):
    plugin_name = "bad_validate"

    async def validate(self, config: ConnectionConfig) -> None:
        raise ConfigError("missing required field: api_key")

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        if False:  # pragma: no cover
            yield {}

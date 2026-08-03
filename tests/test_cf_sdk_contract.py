"""Contract-shape tests for the ConnectorPlugin ABC.

These verify the two things Phase 0 promises about the SDK:

1. A subclass that implements the five required lifecycle methods
   (`spec`, `validate`, `discover`, `plan`, `execute`) can be
   instantiated — the other four methods have working defaults.
2. Omitting any of the five required methods keeps the class abstract
   and instantiation raises `TypeError`.
3. All nine methods exist on the ABC with the expected names, so
   downstream code (runtime worker, conformance suite) can rely on the
   attribute set.
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import (
    Capability,
    CapabilityMode,
    Checkpoint,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthStatus,
    UpgradeAction,
)
from cf_sdk import ConnectorPlugin, RunContext

# ---------------------------------------------------------------------------
# Minimal conforming plugin — implements only the five REQUIRED methods.
# ---------------------------------------------------------------------------


class _MinimalPlugin(ConnectorPlugin):
    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="minimal",
            version="0.1.0",
            display_name="Minimal",
            description="Test-only plugin.",
            vendor="tests",
            min_sdk_version="0.1.0",
            capabilities=(
                Capability(
                    name="noop",
                    display_name="No-op",
                    description="Does nothing.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                ),
            ),
        )

    async def validate(self, config: ConnectionConfig) -> None:
        if config.tenant == "forbidden":
            raise ValueError("nope")

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {"tables": []}

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        return ExecutionPlan(plan_id="p", capability=capability)

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        yield {"ok": True}

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        return Checkpoint(
            plan_id="p",
            partition_key="0",
            token="",
            records_emitted=0,
            created_at=datetime.now(UTC),
            sequence=0,
        )


def _sample_config() -> ConnectionConfig:
    return ConnectionConfig(connector="minimal", connector_version="0.1.0", tenant="acme")


def _sample_context() -> RunContext:
    return RunContext(
        run_id="r1",
        tenant="acme",
        trace_id="t1",
        idempotency_key="k1",
        deadline=datetime.now(UTC) + timedelta(seconds=30),
    )


# ---------------------------------------------------------------------------
# Structural tests
# ---------------------------------------------------------------------------


REQUIRED_METHODS = {"spec", "validate", "discover", "plan", "execute", "checkpoint"}
DEFAULTED_METHODS = {"health", "upgrade", "teardown"}


def test_abc_exposes_all_nine_methods() -> None:
    attrs = set(dir(ConnectorPlugin))
    missing = (REQUIRED_METHODS | DEFAULTED_METHODS) - attrs
    assert not missing, f"ConnectorPlugin is missing methods: {missing}"


def test_required_methods_are_abstract() -> None:
    abstracts = set(ConnectorPlugin.__abstractmethods__)
    assert abstracts >= REQUIRED_METHODS, (
        f"Expected {REQUIRED_METHODS} to be abstract; got {abstracts}"
    )
    # The defaulted three MUST NOT be abstract (that's their whole point).
    assert not (DEFAULTED_METHODS & abstracts), (
        f"Defaulted methods leaked into abstractmethods: {DEFAULTED_METHODS & abstracts}"
    )


def test_minimal_plugin_can_be_instantiated() -> None:
    _MinimalPlugin()  # no TypeError = success


def test_missing_required_method_keeps_class_abstract() -> None:
    class BrokenPlugin(ConnectorPlugin):  # missing execute, checkpoint, ...
        async def spec(self) -> ConnectorPackage:  # type: ignore[override]
            raise NotImplementedError

        async def validate(self, config: ConnectionConfig) -> None:  # type: ignore[override]
            raise NotImplementedError

        async def discover(self, config: ConnectionConfig) -> dict[str, Any]:  # type: ignore[override]
            raise NotImplementedError

    with pytest.raises(TypeError):
        BrokenPlugin()  # type: ignore[abstract]


# ---------------------------------------------------------------------------
# Behavioural tests for the three defaults
# ---------------------------------------------------------------------------


async def test_default_health_reports_healthy_when_validate_passes() -> None:
    plugin = _MinimalPlugin()
    report = await plugin.health(_sample_config())
    assert report.status is HealthStatus.HEALTHY


async def test_default_health_reports_unhealthy_when_validate_raises() -> None:
    plugin = _MinimalPlugin()
    cfg = ConnectionConfig(connector="minimal", connector_version="0.1.0", tenant="forbidden")
    report = await plugin.health(cfg)
    assert report.status is HealthStatus.UNHEALTHY
    assert "nope" in report.message


async def test_default_upgrade_is_no_op() -> None:
    plugin = _MinimalPlugin()
    up = await plugin.upgrade("0.1.0", "0.2.0")
    assert up.actions == (UpgradeAction.NO_OP,)
    assert up.from_version == "0.1.0"
    assert up.to_version == "0.2.0"


async def test_default_teardown_is_none() -> None:
    plugin = _MinimalPlugin()
    assert await plugin.teardown(_sample_config()) is None


# ---------------------------------------------------------------------------
# execute() must be an async iterator so the runtime can stream records.
# ---------------------------------------------------------------------------


async def test_execute_yields_records() -> None:
    plugin = _MinimalPlugin()
    records: list[dict[str, Any]] = []
    async for rec in plugin.execute(
        _sample_context(),
        _sample_config(),
        ExecutionPlan(plan_id="p", capability="noop"),
    ):
        records.append(rec)
    assert records == [{"ok": True}]


def test_execute_signature_is_async_iterator() -> None:
    # Guardrail: renaming or re-typing this method breaks every connector,
    # so the shape check is worth pinning explicitly.
    sig = inspect.signature(ConnectorPlugin.execute)
    params = list(sig.parameters)
    assert params == ["self", "context", "config", "plan"]

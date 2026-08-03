"""Reference echo connector used by the conformance suite as its own target.

Every test in ``tests/conformance/`` runs against every plugin the
``conformance_targets`` fixture yields. Shipping a passing reference
implementation here serves two purposes:

1. It's a smoke test of the conformance suite itself \u2014 if the suite
   is broken, the echo connector will start failing.
2. It's the copy-paste template for real connectors: a minimal
   plugin that touches every method of the 9-method contract.

Behaviour
---------
- ``spec()`` declares one REQUEST_RESPONSE capability named ``echo``.
- ``execute()`` yields one record per key in ``input``, in sorted key
  order. That determinism is what makes ``test_idempotency_under_retry``
  meaningful.
- ``checkpoint()`` reads ``context.attributes['records_emitted']`` and
  ``context.attributes['partition_key']`` so ``test_checkpoint_resumability``
  can verify the store keeps state across attempts.
- ``health()`` inherits the SDK default (HEALTHY iff ``validate`` passes),
  which is what ``test_health_truthfulness`` pins.
- ``teardown()`` is a no-op counter increment on the instance so
  ``test_teardown_cleanliness`` can assert repeated calls don't blow up.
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
from cf_sdk import ConfigError, ConnectorPlugin, RunContext


class EchoConnector(ConnectorPlugin):
    """Deterministic echo plugin used as the reference conformance target."""

    def __init__(self) -> None:
        # Per-instance counters help conformance tests assert side-effect
        # counts without needing global state.
        self.teardown_calls: int = 0

    async def spec(self) -> ConnectorPackage:
        return ConnectorPackage(
            name="echo",
            version="0.1.0",
            display_name="Echo",
            description="Reference conformance-suite target.",
            vendor="platform",
            min_sdk_version="0.1.0",
            capabilities=(
                Capability(
                    name="echo",
                    display_name="Echo",
                    description="Yield one record per input key.",
                    mode=CapabilityMode.REQUEST_RESPONSE,
                ),
            ),
        )

    async def validate(self, config: ConnectionConfig) -> None:
        # Reject a well-known sentinel so ``test_health_truthfulness`` can
        # verify that ``health()`` reports UNHEALTHY when validate fails.
        if config.values.get("_force_invalid") is True:
            raise ConfigError("_force_invalid was set")

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {"streams": [{"name": "echo", "keys": sorted(config.values)}]}

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        return ExecutionPlan(plan_id=f"echo-{capability}", capability=capability)

    async def execute(  # type: ignore[override]
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        # Emit one record per config key, sorted so the order is
        # deterministic across attempts — the property that
        # ``test_idempotency_under_retry`` leans on.
        for k, v in sorted(config.values.items()):
            yield {"key": k, "value": v, "run_id": context.run_id}

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        # Read state from ``context.attributes`` \u2014 the runtime passes
        # last-known progress there in real deployments.
        emitted = int(context.attributes.get("records_emitted", "0"))
        partition = context.attributes.get("partition_key", "0")
        return Checkpoint(
            plan_id="echo-echo",
            partition_key=partition,
            token=f"pos-{emitted}",
            records_emitted=emitted,
            created_at=datetime.now(UTC),
            sequence=max(1, emitted),
        )

    async def teardown(self, config: ConnectionConfig) -> None:
        self.teardown_calls += 1


__all__ = ["EchoConnector"]

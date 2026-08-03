"""ConnectorPlugin — the abstract base class every connector implements.

This ABC is the platform's single stable interface (ADR-0004). Its
shape is deliberately verbose: nine methods, each with a clear input
and output type, and each async so the runtime can drive them from
asyncio without adapters.

Phase 0 provides:
- The abstract signatures (all 9 methods).
- Sensible default implementations for `health`, `upgrade`, and
  `teardown` so trivial connectors don't have to write boilerplate.
- Type coverage that lets `mypy --strict` verify a subclass satisfies
  the contract at CI time (see ``tests/test_contract_shape.py``).

Phase 2 will add: default retry decorators, an executable base class
that composes with the runtime's `ExecuteRequest`, and helper factories
for common connector shapes (REST, DB, queue, file, stream).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

from cf_core import (
    Checkpoint,
    ConnectionConfig,
    ConnectorPackage,
    ExecutionPlan,
    HealthReport,
    HealthStatus,
    UpgradeAction,
    UpgradePlan,
)

from cf_sdk.context import RunContext


class ConnectorPlugin(ABC):
    """The 9-method canonical runtime contract.

    Subclasses MUST implement `spec`, `validate`, `discover`, `plan`, and
    `execute`, and MAY override `checkpoint`, `health`, `upgrade`, and
    `teardown` to replace the defaults below.
    """

    # ----- 1. spec ------------------------------------------------------

    @abstractmethod
    async def spec(self) -> ConnectorPackage:
        """Return the static manifest for this connector version.

        Must be equivalent to the `connector.yaml` bundled in the wheel;
        conformance tests assert the equivalence.
        """

    # ----- 2. validate --------------------------------------------------

    @abstractmethod
    async def validate(self, config: ConnectionConfig) -> None:
        """Validate `config` without touching the target system.

        Raise `ValueError` (or a subclass) on invalid config. A successful
        return means the config is structurally OK; it does NOT mean the
        target is reachable — that's what `health()` is for.
        """

    # ----- 3. discover --------------------------------------------------

    @abstractmethod
    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        """Probe the target and return its discoverable catalog.

        The return shape is connector-specific (tables, endpoints,
        topics, ...). It MUST be JSON-serialisable; the control plane
        stores it verbatim as the discovered catalog.
        """

    # ----- 4. plan ------------------------------------------------------

    @abstractmethod
    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        """Build a serialisable ExecutionPlan for one capability call."""

    # ----- 5. execute ---------------------------------------------------

    @abstractmethod
    def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        """Perform the work described by `plan`.

        Yields records (or record batches — connector's choice, subject
        to conformance). Must be idempotent under retry: running the
        same `(plan, context.idempotency_key)` twice must have the same
        externally observable effect as running it once.

        Note: this is declared as returning an ``AsyncIterator`` rather
        than being an ``async def`` itself. Concrete implementations are
        expected to be async generators, i.e. ``async def execute(...)``
        with ``yield`` statements — that satisfies this return type.
        """

    # ----- 6. checkpoint ------------------------------------------------

    @abstractmethod
    async def checkpoint(self, context: RunContext) -> Checkpoint:
        """Return the current checkpoint for the in-flight partition.

        Called by the runtime between batches. Must be cheap; do NOT
        query the target system here — return what's already in memory.
        """

    # ----- 7. health ----------------------------------------------------

    async def health(self, config: ConnectionConfig) -> HealthReport:
        """Default: pass validate() -> HEALTHY, else UNHEALTHY.

        Override to actually probe the target (auth check, ping, etc.).
        The default is safe but uninformative.
        """
        try:
            await self.validate(config)
        except Exception as exc:
            return HealthReport(status=HealthStatus.UNHEALTHY, message=str(exc))
        return HealthReport(status=HealthStatus.HEALTHY, message="config valid")

    # ----- 8. upgrade ---------------------------------------------------

    async def upgrade(self, from_version: str, to_version: str) -> UpgradePlan:
        """Default: no-op upgrade.

        Override to declare migrations required to move a live
        connection between package versions. The runtime sequences the
        returned actions before switching traffic to `to_version`.
        """
        return UpgradePlan(
            from_version=from_version,
            to_version=to_version,
            actions=(UpgradeAction.NO_OP,),
        )

    # ----- 9. teardown --------------------------------------------------

    async def teardown(self, config: ConnectionConfig) -> None:
        """Default: no-op.

        Override to release remote resources created by this connector
        (webhook subscriptions, temp tables, holds, cursors). MUST be
        idempotent — the runtime may call it more than once during a
        connection's decommissioning.
        """
        return None

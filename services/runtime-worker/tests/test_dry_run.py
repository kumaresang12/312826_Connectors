"""Tests for Phase 11 Slice 11.4 -- executor dry-run mode.

Contract exercised:

* ``RunRequest.dry_run == True`` AND
  ``RunRequest.dry_run_supported == True`` -> the executor calls
  ``validate`` + ``plan`` on the plugin but SKIPS ``execute``, and the
  ``RunResult`` carries a single ``dry_run`` record with the serialised
  ``ExecutionPlan``.

* ``RunRequest.dry_run == True`` AND
  ``RunRequest.dry_run_supported == False`` -> the executor refuses
  with a ``TerminalError`` (the ``RunResult`` has status
  ``terminal_error``). This is the fail-closed rule that keeps a
  malicious client from smuggling a "dry-run" against a WRITE
  capability that hasn't declared the hint.

* ``RunRequest.dry_run == False`` -> normal path is unchanged;
  ``execute`` is called (regression guard for slices 11.1-11.3).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cf_core import Checkpoint, ConnectionConfig, ExecutionPlan, PlanPartition
from cf_sdk import ConnectorPlugin, RunContext

from runtime_worker.bus import RunRequest
from runtime_worker.executor import Executor


class RecordingPlugin(ConnectorPlugin):
    """Fake plugin that records which lifecycle methods were called."""

    def __init__(self, *, records: list[dict[str, Any]] | None = None) -> None:
        self.calls: list[str] = []
        self._records = records if records is not None else [{"hello": "world"}]

    def spec(self):  # pragma: no cover - not exercised by these tests
        raise NotImplementedError

    async def validate(self, config: ConnectionConfig) -> None:
        self.calls.append("validate")

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        self.calls.append("discover")
        return {}

    async def plan(
        self,
        config: ConnectionConfig,
        capability: str,
        input: dict[str, Any],
    ) -> ExecutionPlan:
        self.calls.append("plan")
        return ExecutionPlan(
            plan_id="plan-1",
            capability=capability,
            partitions=(
                PlanPartition(key="p0", estimated_records=3),
                PlanPartition(key="p1", estimated_records=4),
            ),
            batch_size=100,
            hints={"where": "created_at >= '2024-01-01'"},
        )

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append("execute")
        for record in self._records:
            yield record

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        self.calls.append("checkpoint")
        return Checkpoint(partition_key="p0", cursor={"offset": 0}, sequence=1)

    async def health(self) -> dict[str, Any]:  # pragma: no cover
        return {"ok": True}

    async def upgrade(self, from_version: str, to_version: str) -> None:  # pragma: no cover
        pass

    async def teardown(self) -> None:  # pragma: no cover
        pass


def _make_request(
    *,
    dry_run: bool = False,
    dry_run_supported: bool = False,
    capability: str = "orders_write",
) -> RunRequest:
    return RunRequest(
        run_id="run-1",
        tenant="acme",
        connector="salesforce",
        connector_version="1.2.3",
        capability=capability,
        config_values={},
        secret_refs={"vault_ref": "vault://kv/data/x#password"},
        input={"order": 42},
        idempotency_key="idem-1",
        trace_id="trace-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        dry_run=dry_run,
        dry_run_supported=dry_run_supported,
    )


# ---------------------------------------------------------------------------
# Regression: dry_run=False keeps the pre-Phase-11 behaviour
# ---------------------------------------------------------------------------


class TestDryRunOffIsUnchanged:
    async def test_execute_is_called_when_dry_run_is_false(self) -> None:
        plugin = RecordingPlugin(records=[{"a": 1}, {"a": 2}])
        executor = Executor()
        result = await executor.run_once(plugin, _make_request(dry_run=False))
        assert result.status == "ok"
        assert plugin.calls == ["validate", "plan", "execute", "checkpoint"]
        assert result.records == [{"a": 1}, {"a": 2}]


# ---------------------------------------------------------------------------
# Happy path: dry_run supported
# ---------------------------------------------------------------------------


class TestDryRunHappyPath:
    async def test_execute_is_skipped_and_plan_is_returned(self) -> None:
        plugin = RecordingPlugin()
        executor = Executor()
        result = await executor.run_once(
            plugin,
            _make_request(dry_run=True, dry_run_supported=True),
        )
        assert result.status == "ok"
        assert plugin.calls == ["validate", "plan"]  # NO execute, NO checkpoint
        assert len(result.records) == 1
        report = result.records[0]
        assert report["dry_run"] is True
        assert report["capability"] == "orders_write"
        assert report["planned_partitions"] == 2
        # ``plan`` is the ExecutionPlan model_dump'd; sanity-check a
        # couple of nested fields to prove it round-tripped.
        plan_dump = report["plan"]
        assert isinstance(plan_dump, dict)
        assert plan_dump["plan_id"] == "plan-1"
        assert plan_dump["capability"] == "orders_write"
        assert len(plan_dump["partitions"]) == 2

    async def test_dry_run_does_not_call_checkpoint(self) -> None:
        plugin = RecordingPlugin()
        executor = Executor()
        await executor.run_once(
            plugin,
            _make_request(dry_run=True, dry_run_supported=True),
        )
        assert "checkpoint" not in plugin.calls


# ---------------------------------------------------------------------------
# Fail-closed: dry_run requested but capability doesn't declare support
# ---------------------------------------------------------------------------


class TestDryRunFailClosed:
    async def test_dry_run_without_support_is_terminal_error(self) -> None:
        plugin = RecordingPlugin()
        executor = Executor()
        result = await executor.run_once(
            plugin,
            _make_request(dry_run=True, dry_run_supported=False),
        )
        assert result.status == "terminal_error"
        assert result.error_type == "TerminalError"
        assert "dryRunSupported" in (result.error_message or "")
        # validate + plan happened before the guard fires (the guard
        # runs after plan() so the report we DON'T return still had a
        # chance to be built); execute must not have been called.
        assert "execute" not in plugin.calls
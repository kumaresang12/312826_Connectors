"""Tests for Milestone 0 production hardening (A-P0 + A-P3).

Contracts exercised:

* **A-P0 guardrail** — a ``RunRequest.bulk == True`` run is refused on the
  :execute path with a ``TerminalError`` (bulk output must stream through
  the ingestion pipeline, never buffer into one ``RunResult``). Dry-run of
  a bulk capability is still allowed (no execution, no buffering).

* **A-P0 bounded buffer** — the :execute path fails a run as terminal when
  the emitted records exceed either the record-count cap or the
  approximate byte cap, with a "route through the streaming ingestion
  path" message.

* **A-P3 deadline** — a run whose deadline has already elapsed is refused
  before execution; a run that exceeds its deadline mid-execute is a
  ``retryable_error`` (transient), not terminal.

* **Regression** — a bounded run under the caps and within the deadline is
  unaffected (``ok`` with all records).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import Checkpoint, ConnectionConfig, ExecutionPlan, PlanPartition
from cf_sdk import ConnectorPlugin, RunContext
from runtime_worker.bus import RunRequest
from runtime_worker.executor import Executor


class StreamingPlugin(ConnectorPlugin):
    """Fake plugin whose ``execute`` yields configurable records.

    ``sleep`` (seconds) is awaited before the first yield so tests can
    drive the deadline path deterministically.
    """

    def __init__(
        self,
        *,
        records: list[dict[str, Any]] | None = None,
        sleep: float | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._records = records if records is not None else [{"hello": "world"}]
        self._sleep = sleep

    def spec(self):  # pragma: no cover - not exercised
        raise NotImplementedError

    async def validate(self, config: ConnectionConfig) -> None:
        self.calls.append("validate")

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:  # pragma: no cover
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
            partitions=(PlanPartition(key="p0", estimated_records=1),),
            batch_size=100,
            hints={},
        )

    async def execute(
        self,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append("execute")
        if self._sleep is not None:
            await asyncio.sleep(self._sleep)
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
    bulk: bool = False,
    dry_run: bool = False,
    dry_run_supported: bool = False,
    deadline: datetime | None = None,
    capability: str = "list_things",
) -> RunRequest:
    return RunRequest(
        run_id="run-1",
        tenant="acme",
        connector="salesforce",
        connector_version="1.2.3",
        capability=capability,
        config_values={},
        secret_refs={"vault_ref": "vault://kv/data/x#password"},
        input={},
        idempotency_key="idem-1",
        trace_id="trace-1",
        deadline=deadline or (datetime.now(UTC) + timedelta(minutes=5)),
        bulk=bulk,
        dry_run=dry_run,
        dry_run_supported=dry_run_supported,
    )


# ---------------------------------------------------------------------------
# A-P0 — bulk guardrail
# ---------------------------------------------------------------------------


class TestBulkGuardrail:
    async def test_bulk_capability_is_refused_on_execute_path(self) -> None:
        plugin = StreamingPlugin(records=[{"a": 1}])
        result = await Executor().run_once(plugin, _make_request(bulk=True))
        assert result.status == "terminal_error"
        assert result.error_type == "TerminalError"
        assert "A-P0" in (result.error_message or "")
        # execute() must never have been called for a bulk run.
        assert "execute" not in plugin.calls

    async def test_bulk_dry_run_is_still_allowed(self) -> None:
        # Dry-run does not execute (no buffering), so the guardrail must
        # not block it — it returns the plan.
        plugin = StreamingPlugin(records=[{"a": 1}])
        result = await Executor().run_once(
            plugin, _make_request(bulk=True, dry_run=True, dry_run_supported=True)
        )
        assert result.status == "ok"
        assert "execute" not in plugin.calls


# ---------------------------------------------------------------------------
# A-P0 — bounded buffer
# ---------------------------------------------------------------------------


class TestBoundedBuffer:
    async def test_record_count_cap_trips(self) -> None:
        plugin = StreamingPlugin(records=[{"n": i} for i in range(5)])
        executor = Executor(max_result_records=2)
        result = await executor.run_once(plugin, _make_request())
        assert result.status == "terminal_error"
        assert result.error_type == "TerminalError"
        assert "record cap" in (result.error_message or "")

    async def test_byte_cap_trips(self) -> None:
        big = {"blob": "x" * 10_000}
        plugin = StreamingPlugin(records=[big])
        executor = Executor(max_result_bytes=1024)
        result = await executor.run_once(plugin, _make_request())
        assert result.status == "terminal_error"
        assert result.error_type == "TerminalError"
        assert "result-size cap" in (result.error_message or "")

    async def test_bounded_run_under_caps_is_ok(self) -> None:
        plugin = StreamingPlugin(records=[{"a": 1}, {"a": 2}])
        executor = Executor(max_result_records=10, max_result_bytes=1_000_000)
        result = await executor.run_once(plugin, _make_request())
        assert result.status == "ok"
        assert result.records == [{"a": 1}, {"a": 2}]
        assert plugin.calls == ["validate", "plan", "execute", "checkpoint"]


# ---------------------------------------------------------------------------
# A-P3 — deadline enforcement
# ---------------------------------------------------------------------------


class TestDeadline:
    async def test_elapsed_deadline_refused_before_execute(self) -> None:
        plugin = StreamingPlugin(records=[{"a": 1}])
        past = datetime.now(UTC) - timedelta(seconds=1)
        result = await Executor().run_once(plugin, _make_request(deadline=past))
        assert result.status == "retryable_error"
        assert "deadline elapsed" in (result.error_message or "")
        assert "execute" not in plugin.calls

    async def test_deadline_exceeded_during_execute_is_retryable(self) -> None:
        # Execute sleeps well past the tight deadline -> timeout -> retryable.
        plugin = StreamingPlugin(records=[{"a": 1}], sleep=5.0)
        soon = datetime.now(UTC) + timedelta(milliseconds=50)
        result = await Executor().run_once(plugin, _make_request(deadline=soon))
        assert result.status == "retryable_error"
        assert "exceeded its deadline" in (result.error_message or "")
        assert "execute" in plugin.calls

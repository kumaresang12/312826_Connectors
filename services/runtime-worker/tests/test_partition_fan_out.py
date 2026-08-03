"""A-P5 tests: partition fan-out.

Contract exercised (worker-side coordinator fan-out — ``plan()`` runs in the
worker, so the scheduler cannot fan out):

* A coordinator run (no ``partition_key``) whose plan has >1 partition, with a
  wired ``ChildDispatcher``, emits **one pinned child per partition** onto the
  runs stream and does NOT execute itself.
* A pinned child (``partition_key`` set) re-plans, filters the plan to its one
  partition, and executes only that slice (loop guard: children never re-fan).
* A single-partition plan runs whole in one run — unchanged behaviour.
* Without a dispatcher, fan-out is disabled: the whole multi-partition plan
  runs in one execute (pre-A-P5 behaviour).
* Fan-out is idempotent (a coordinator retry re-emits the same child ids), dry
  runs never fan out, and the fan-out count is capped.
* End-to-end through the ``Worker`` + ``InMemoryBus``: children loop back into
  the same queue and each executes its partition.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from cf_core import Checkpoint, ConnectionConfig, ExecutionPlan, PlanPartition
from cf_sdk import ConnectorPlugin, RunContext
from runtime_worker.bus import InMemoryBus, RunRequest
from runtime_worker.executor import Executor
from runtime_worker.loader import PluginLoader
from runtime_worker.worker import Worker

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FanOutPlugin(ConnectorPlugin):
    """Plugin whose plan carries ``partition_keys`` (from ctor or ``input``).

    ``execute`` records the partition keys of the plan it was handed so tests
    can prove a pinned child only saw its own partition, and yields one record
    per partition in that (already filtered) plan.
    """

    def __init__(self, *, partition_keys: list[str] | None = None) -> None:
        self._partition_keys = partition_keys
        self.executed_plans: list[tuple[str, ...]] = []
        self.plan_calls = 0

    def _keys(self, input: dict[str, Any]) -> list[str]:
        if self._partition_keys is not None:
            return self._partition_keys
        keys = input.get("partition_keys")
        return list(keys) if isinstance(keys, list) and keys else ["p0"]

    def spec(self):  # pragma: no cover - not exercised
        raise NotImplementedError

    async def validate(self, config: ConnectionConfig) -> None:
        pass

    async def discover(self, config: ConnectionConfig) -> dict[str, Any]:
        return {}

    async def plan(
        self, config: ConnectionConfig, capability: str, input: dict[str, Any]
    ) -> ExecutionPlan:
        self.plan_calls += 1
        return ExecutionPlan(
            plan_id="plan-1",
            capability=capability,
            partitions=tuple(PlanPartition(key=k) for k in self._keys(input)),
        )

    async def execute(
        self, context: RunContext, config: ConnectionConfig, plan: ExecutionPlan
    ) -> AsyncIterator[dict[str, Any]]:
        self.executed_plans.append(tuple(p.key for p in plan.partitions))
        for p in plan.partitions:
            yield {"partition": p.key}

    async def checkpoint(self, context: RunContext) -> Checkpoint:
        return Checkpoint(partition_key="p0", cursor={"o": 0}, sequence=1)

    async def health(self) -> dict[str, Any]:  # pragma: no cover
        return {"ok": True}

    async def upgrade(self, from_version: str, to_version: str) -> None:  # pragma: no cover
        pass

    async def teardown(self) -> None:  # pragma: no cover
        pass


class _RecordingDispatcher:
    """A ``ChildDispatcher`` that just captures what it was handed."""

    def __init__(self) -> None:
        self.dispatched: list[RunRequest] = []

    async def dispatch(self, request: RunRequest) -> None:
        self.dispatched.append(request)


def _request(
    *,
    run_id: str = "run-1",
    capability: str = "sync_docs",
    partition_key: str | None = None,
    dry_run: bool = False,
    dry_run_supported: bool = False,
    input: dict[str, Any] | None = None,
) -> RunRequest:
    return RunRequest(
        run_id=run_id,
        tenant="acme",
        connector="salesforce",
        connector_version="1.2.3",
        capability=capability,
        input=input or {},
        idempotency_key="idem-1",
        trace_id="trace-1",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        partition_key=partition_key,
        dry_run=dry_run,
        dry_run_supported=dry_run_supported,
    )


# ---------------------------------------------------------------------------
# Coordinator fan-out
# ---------------------------------------------------------------------------


class TestCoordinatorFanOut:
    async def test_fans_out_one_child_per_partition(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1", "p2"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        result = await executor.run_once(plugin, _request(run_id="coord"))

        # Coordinator did NOT execute — it only planned and fanned out.
        assert plugin.executed_plans == []
        assert result.status == "ok"
        report = result.records[0]
        assert report["fan_out"] is True
        assert report["partitions"] == 3
        assert len(report["children"]) == 3

        assert len(dispatcher.dispatched) == 3
        keys = {c.partition_key for c in dispatcher.dispatched}
        assert keys == {"p0", "p1", "p2"}
        for child in dispatcher.dispatched:
            assert child.parent_run_id == "coord"
            assert child.attempt == 1
            assert child.dispatched_at is None
            assert child.run_id != "coord"  # distinct child id
            assert "~p~" in child.run_id

    async def test_single_partition_plan_runs_whole_no_fan_out(self) -> None:
        plugin = FanOutPlugin(partition_keys=["only"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        result = await executor.run_once(plugin, _request())

        assert dispatcher.dispatched == []  # no fan-out
        assert plugin.executed_plans == [("only",)]  # executed the whole plan
        assert result.records == [{"partition": "only"}]

    async def test_no_dispatcher_disables_fan_out(self) -> None:
        # Backward compat: without a dispatcher a multi-partition plan runs
        # whole in one execute rather than fanning out.
        plugin = FanOutPlugin(partition_keys=["p0", "p1"])
        executor = Executor()  # no child_dispatcher

        result = await executor.run_once(plugin, _request())

        assert plugin.executed_plans == [("p0", "p1")]
        assert result.records == [{"partition": "p0"}, {"partition": "p1"}]

    async def test_fan_out_is_capped(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1", "p2"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher, max_fan_out=2)

        result = await executor.run_once(plugin, _request())

        assert result.status == "terminal_error"
        assert "fan-out cap" in (result.error_message or "")
        assert dispatcher.dispatched == []  # nothing emitted past the cap

    async def test_coordinator_retry_reemits_same_child_ids(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        await executor.run_once(plugin, _request(run_id="coord"))
        first = [c.run_id for c in dispatcher.dispatched]
        dispatcher.dispatched.clear()
        await executor.run_once(plugin, _request(run_id="coord"))
        second = [c.run_id for c in dispatcher.dispatched]

        assert first == second  # deterministic ⇒ idempotent fan-out


# ---------------------------------------------------------------------------
# Pinned children
# ---------------------------------------------------------------------------


class TestPinnedChild:
    async def test_pinned_child_executes_only_its_partition(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1", "p2"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        result = await executor.run_once(
            plugin, _request(run_id="child-p1", partition_key="p1")
        )

        # Re-planned (3 partitions) then filtered to the one pinned partition.
        assert plugin.executed_plans == [("p1",)]
        assert result.records == [{"partition": "p1"}]
        assert dispatcher.dispatched == []  # a child never re-fans

    async def test_pinned_unknown_partition_is_terminal(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        result = await executor.run_once(
            plugin, _request(partition_key="nope")
        )

        assert result.status == "terminal_error"
        assert "partition_key" in (result.error_message or "")
        assert plugin.executed_plans == []
        assert dispatcher.dispatched == []


# ---------------------------------------------------------------------------
# Dry run does not fan out
# ---------------------------------------------------------------------------


class TestDryRunNeverFansOut:
    async def test_multi_partition_dry_run_reports_not_fans_out(self) -> None:
        plugin = FanOutPlugin(partition_keys=["p0", "p1", "p2"])
        dispatcher = _RecordingDispatcher()
        executor = Executor(child_dispatcher=dispatcher)

        result = await executor.run_once(
            plugin, _request(dry_run=True, dry_run_supported=True)
        )

        assert dispatcher.dispatched == []  # dry run never fans out
        assert plugin.executed_plans == []
        report = result.records[0]
        assert report["dry_run"] is True
        assert report["planned_partitions"] == 3


# ---------------------------------------------------------------------------
# End-to-end through the Worker + InMemoryBus
# ---------------------------------------------------------------------------


class TestEndToEndThroughWorker:
    async def test_children_loop_back_and_execute(self) -> None:
        loader = PluginLoader()
        loader.register("salesforce", FanOutPlugin)
        bus = InMemoryBus()
        # The bus is Source, Sink AND ChildDispatcher, so children loop back
        # into the same queue this worker consumes.
        executor = Executor(child_dispatcher=bus)

        await bus.submit(
            _request(run_id="coord", input={"partition_keys": ["p0", "p1"]})
        )

        # Pump until the coordinator + both children have produced results,
        # then close the bus so the loop drains (mirrors test_worker._pump).
        worker = Worker(loader=loader, executor=executor, source=bus, sink=bus)
        task = asyncio.create_task(worker.run_forever())
        deadline = asyncio.get_event_loop().time() + 5.0
        while len(bus.results) < 3:
            if asyncio.get_event_loop().time() > deadline:
                break
            await asyncio.sleep(0.01)
        await bus.close()
        await task

        # One coordinator result (fan-out) + one result per child.
        by_run = {r.run_id: r for r in bus.results}
        coord = by_run["coord"]
        assert coord.records[0]["fan_out"] is True
        assert coord.records[0]["partitions"] == 2

        child_results = [r for r in bus.results if r.run_id != "coord"]
        assert len(child_results) == 2
        partitions_executed = sorted(
            r.records[0]["partition"] for r in child_results
        )
        assert partitions_executed == ["p0", "p1"]

"""Worker unit tests \u2014 wiring loader + executor + bus."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from _plugins import EchoPlugin, TerminalPlugin
from runtime_worker import (
    Executor,
    InMemoryBus,
    PluginLoader,
    RunRequest,
    Worker,
)


def _req(connector: str, **overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": f"run-{connector}",
        "tenant": "acme",
        "connector": connector,
        "connector_version": "0.1.0",
        "capability": "run",
        "config_values": {},
        "secret_refs": {},
        "input": {},
        "idempotency_key": f"idem-{connector}",
        "trace_id": f"trace-{connector}",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


async def _pump(worker: Worker, bus: InMemoryBus, expected_events: int) -> None:
    """Run the worker until ``expected_events`` results/DLQs have landed.

    Uses a short timeout so a bug in worker plumbing surfaces as a
    test failure, not a hang.
    """
    task = asyncio.create_task(worker.run_forever())
    deadline = asyncio.get_event_loop().time() + 5.0
    while (len(bus.results) + len(bus.dlq)) < expected_events:
        if asyncio.get_event_loop().time() > deadline:
            break
        await asyncio.sleep(0.01)
    await bus.close()
    await task


# ---------------------------------------------------------------------------
# Happy path \u2014 successful run lands in results
# ---------------------------------------------------------------------------


async def test_worker_routes_ok_to_results_sink() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    bus = InMemoryBus()
    await bus.submit(_req("echo"))

    worker = Worker(loader=loader, executor=Executor(), source=bus, sink=bus)
    await _pump(worker, bus, expected_events=1)

    assert len(bus.results) == 1
    assert bus.dlq == []
    assert bus.results[0].status == "ok"


# ---------------------------------------------------------------------------
# Terminal error \u2014 goes to DLQ, NOT results
# ---------------------------------------------------------------------------


async def test_worker_routes_terminal_error_to_dlq() -> None:
    loader = PluginLoader()
    loader.register("terminal", TerminalPlugin)
    bus = InMemoryBus()
    await bus.submit(_req("terminal"))

    worker = Worker(loader=loader, executor=Executor(), source=bus, sink=bus)
    await _pump(worker, bus, expected_events=1)

    assert bus.results == []
    assert len(bus.dlq) == 1
    _req_out, dlq_result = bus.dlq[0]
    assert dlq_result.status == "terminal_error"
    assert dlq_result.error_type == "AuthError"


# ---------------------------------------------------------------------------
# Unknown connector \u2014 goes straight to DLQ with UnknownConnector marker
# ---------------------------------------------------------------------------


async def test_worker_dlqs_unknown_connector() -> None:
    loader = PluginLoader()  # nothing registered
    bus = InMemoryBus()
    await bus.submit(_req("does-not-exist"))

    worker = Worker(loader=loader, executor=Executor(), source=bus, sink=bus)
    await _pump(worker, bus, expected_events=1)

    assert bus.results == []
    assert len(bus.dlq) == 1
    _, dlq_result = bus.dlq[0]
    assert dlq_result.error_type == "UnknownConnector"


# ---------------------------------------------------------------------------
# Multiple messages get processed in order
# ---------------------------------------------------------------------------


async def test_worker_processes_multiple_requests_in_order() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    bus = InMemoryBus()
    for i in range(3):
        await bus.submit(_req("echo", run_id=f"run-{i}", idempotency_key=f"idem-{i}"))

    worker = Worker(loader=loader, executor=Executor(), source=bus, sink=bus)
    await _pump(worker, bus, expected_events=3)

    assert [r.run_id for r in bus.results] == ["run-0", "run-1", "run-2"]
    assert bus.dlq == []


# ---------------------------------------------------------------------------
# stop() drains the loop cleanly
# ---------------------------------------------------------------------------


async def test_worker_stop_terminates_run_forever() -> None:
    loader = PluginLoader()
    loader.register("echo", EchoPlugin)
    bus = InMemoryBus()
    worker = Worker(loader=loader, executor=Executor(), source=bus, sink=bus)

    task = asyncio.create_task(worker.run_forever())
    # Give the loop one tick to start.
    await asyncio.sleep(0.01)
    assert worker.is_running
    await worker.stop()
    await asyncio.wait_for(task, timeout=2.0)
    assert not worker.is_running
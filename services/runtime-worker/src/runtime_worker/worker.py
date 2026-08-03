"""Worker \u2014 the runtime-plane long-running async loop.

Responsibilities:

- Pull ``RunRequest`` messages from a ``Source``.
- Look up the connector plugin for each request via ``PluginLoader``.
- Delegate to ``Executor.run_once`` for the actual work.
- Route results through the ``Sink``:
    * ``ok`` and ``retryable_error`` \u2192 ``sink.emit_result``.
      (Re-enqueue on retry is the scheduler's job in Slice 2.8, not
      the worker's \u2014 keeping this side dumb.)
    * ``terminal_error`` \u2192 ``sink.emit_dlq``.

The worker is deliberately single-consumer per instance. Concurrency
scales horizontally by running more worker replicas under Kubernetes,
not by threading inside a process (asyncio-first, matches the
platform-wide concurrency model).
"""

from __future__ import annotations

import asyncio
import logging

from cf_telemetry import (
    CAPABILITY_LATENCY,
    CAPABILITY_RUNS,
    configure as configure_telemetry,
    get_tracer,
)

from runtime_worker.bus import RunRequest, RunResult, Sink, Source
from runtime_worker.executor import Executor
from runtime_worker.loader import PluginLoader

log = logging.getLogger(__name__)

configure_telemetry("runtime-worker")
_tracer = get_tracer("runtime-worker")


class Worker:
    """Async consumer that drives connector runs off a message source."""

    __slots__ = ("_executor", "_loader", "_running", "_sink", "_source")

    def __init__(
        self,
        *,
        loader: PluginLoader,
        executor: Executor,
        source: Source,
        sink: Sink,
    ) -> None:
        self._loader = loader
        self._executor = executor
        self._source = source
        self._sink = sink
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    async def run_forever(self) -> None:
        """Consume until the source terminates or ``stop()`` is called."""
        self._running = True
        try:
            async for request in self._source.stream():
                await self._handle(request)
        finally:
            self._running = False

    async def stop(self) -> None:
        """Signal the worker to drain.

        Closing the source is the canonical shutdown path: the async
        iterator finishes and ``run_forever`` returns. The sink is
        closed here so callers get one clean teardown method.
        """
        await self._source.close()
        await self._sink.close()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _handle(self, request: RunRequest) -> None:
        import time as _time

        started = _time.perf_counter()

        def _observe(outcome: str) -> None:
            CAPABILITY_RUNS.labels(
                "runtime-worker", request.connector, request.capability, outcome
            ).inc()
            CAPABILITY_LATENCY.labels(
                "runtime-worker", request.connector, request.capability
            ).observe(_time.perf_counter() - started)

        with _tracer.start_as_current_span(
            f"run {request.connector}.{request.capability}",
            attributes={
                "cf.connector": request.connector,
                "cf.capability": request.capability,
                "cf.tenant": request.tenant,
                "cf.run_id": request.run_id,
                "cf.trace_id": request.trace_id or "",
                "cf.attempt": request.attempt,
            },
        ):
            try:
                plugin_cls = self._loader.get(request.connector)
            except KeyError:
                log.error(
                    "no plugin registered for connector %r (run %s)",
                    request.connector,
                    request.run_id,
                )
                dlq = RunResult(
                    run_id=request.run_id,
                    tenant=request.tenant,
                    connector=request.connector,
                    capability=request.capability,
                    connection_id=request.connection_id,
                    status="terminal_error",
                    error_type="UnknownConnector",
                    error_message=f"no plugin registered for {request.connector!r}",
                    attempts=request.attempt,
                )
                await self._sink.emit_dlq(request, dlq)
                _observe("error")
                return

            plugin = plugin_cls()
            result = await self._executor.run_once(plugin, request)
            if result.status == "terminal_error":
                await self._sink.emit_dlq(request, result)
                _observe("error")
            elif result.status == "retryable_error":
                await self._sink.emit_result(result)
                _observe("error")
            else:
                await self._sink.emit_result(result)
                _observe("ok")


async def run_worker(
    *,
    loader: PluginLoader,
    executor: Executor,
    source: Source,
    sink: Sink,
    stop_after: float | None = None,
) -> Worker:
    """Convenience runner \u2014 constructs a ``Worker`` and awaits it.

    ``stop_after`` (seconds) is a test hook that cancels the loop
    after a bounded delay to prevent hanging suites.
    """
    worker = Worker(loader=loader, executor=executor, source=source, sink=sink)
    if stop_after is None:
        await worker.run_forever()
    else:
        task = asyncio.create_task(worker.run_forever())
        try:
            await asyncio.wait_for(task, timeout=stop_after)
        except TimeoutError:
            await worker.stop()
            await task
    return worker


__all__ = ["Worker", "run_worker"]
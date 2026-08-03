"""Runnable entry point for ``python -m retry_orchestrator``.

Boots the retry loop from ``CF_RETRY_*`` env via
:func:`retry_orchestrator.composition.build_composition`. Supports:

* ``--check`` — assemble the composition and exit 0 without opening a
  Kafka connection or entering the loop. Used by the Docker healthcheck
  and by CI to prove wiring succeeds.
* clean shutdown on SIGTERM / SIGINT — consumers are stopped, the
  producer + engine are closed, and the loop drains.

Three concurrent tasks make up the loop:

1. ``cf.runs.*``   consumer → ``orchestrator.on_request`` (remember dispatch)
2. ``cf.results.*`` consumer → ``orchestrator.on_result`` (retry / DLQ / forget)
3. a poll loop → ``orchestrator.drain_due`` (+ periodic orphan sweep)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Sequence

from runtime_worker.kafka import decode_request

from retry_orchestrator.composition import Composition, build_composition
from retry_orchestrator.kafka import decode_result

log = logging.getLogger("retry_orchestrator")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="retry-orchestrator")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build the composition and exit 0 without entering the loop.",
    )
    parser.add_argument("--log-level", default="info", help="Root log level.")
    return parser


async def _poll_loop(comp: Composition, stop: asyncio.Event) -> None:
    """Drain due retries and sweep orphans until ``stop`` is set."""
    settings = comp.settings
    interval = max(0.1, settings.poll_interval_seconds)
    # Sweep orphans roughly every ~50 poll ticks (cheap; hygiene only).
    sweep_every = max(1, 50)
    tick = 0
    while not stop.is_set():
        try:
            await comp.orchestrator.drain_due(limit=settings.claim_batch)
            tick += 1
            if tick % sweep_every == 0:
                swept = await comp.orchestrator.sweep_orphans(
                    ttl_seconds=settings.orphan_ttl_seconds
                )
                if swept:
                    log.info("swept %d orphaned dispatched run(s)", swept)
        except Exception:  # pragma: no cover - defensive; loop must survive
            log.exception("poll loop tick failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)


async def _run() -> None:
    comp = build_composition()
    settings = comp.settings

    if comp.in_memory:
        log.warning(
            "retry-orchestrator booted WITHOUT Kafka (bootstrap/connectors "
            "unset) — running idle. Set CF_RETRY_KAFKA_BOOTSTRAP_SERVERS + "
            "CF_RETRY_CONNECTORS to activate."
        )

    stop = asyncio.Event()

    def _request_stop(signame: str) -> None:
        log.info("received %s; draining retry-orchestrator", signame)
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        # add_signal_handler is POSIX-only; on other platforms container
        # termination simply kills the process.
        with contextlib.suppress(NotImplementedError):  # pragma: no cover - non-POSIX
            loop.add_signal_handler(sig, _request_stop, sig.name)

    async def _on_request(payload: bytes) -> None:
        await comp.orchestrator.on_request(decode_request(payload))

    async def _on_result(payload: bytes) -> None:
        await comp.orchestrator.on_result(decode_result(payload))

    tasks: list[asyncio.Task[None]] = [asyncio.create_task(_poll_loop(comp, stop))]
    runs_consumer = comp._runs_consumer
    results_consumer = comp._results_consumer
    if runs_consumer is not None and results_consumer is not None:
        tasks.append(asyncio.create_task(runs_consumer.run(_on_request)))
        tasks.append(asyncio.create_task(results_consumer.run(_on_result)))

    log.info(
        "retry-orchestrator booted connectors=%s max_attempts=%d "
        "base_delay=%.2fs max_delay=%.2fs store=%s",
        ",".join(settings.connector_names) or "(none)",
        settings.max_attempts,
        settings.base_delay_seconds,
        settings.max_delay_seconds,
        "sql" if settings.database_url else "memory",
    )

    async def _await_stop() -> None:
        await stop.wait()
        for consumer in (runs_consumer, results_consumer):
            if consumer is not None:
                await consumer.close()
        kafka_publisher = comp._kafka_publisher
        if kafka_publisher is not None:
            await kafka_publisher.close()
        engine = comp._engine
        if engine is not None:
            await engine.dispose()
        for task in tasks:
            task.cancel()

    await asyncio.gather(*tasks, _await_stop(), return_exceptions=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.check:
        comp = build_composition()
        assert comp is not None
        return 0

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:  # pragma: no cover - interactive
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

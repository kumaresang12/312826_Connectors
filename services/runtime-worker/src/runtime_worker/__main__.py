"""Runnable entry point for ``python -m runtime_worker``.

Boots the runtime-worker loop from ``CF_WORKER_*`` env vars via
:func:`runtime_worker.composition.build_composition`. Supports:

* ``--check`` — assemble the composition and exit 0 without opening
  a Kafka connection or entering the loop. Used by the Docker
  healthcheck and by CI to prove wiring succeeds.
* clean shutdown on SIGTERM / SIGINT — the worker's ``stop()`` closes
  the source, the loop drains, and the sink is closed on the way out.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence

from runtime_worker.composition import build_composition

log = logging.getLogger("runtime_worker")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="runtime-worker")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build the composition and exit 0 without entering the loop.",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        help="Root log level (default: info).",
    )
    return parser


async def _run() -> None:
    """Assemble the composition and drive it until a stop signal fires."""
    comp = build_composition()

    stop_event = asyncio.Event()

    def _request_stop(signame: str) -> None:
        log.info("received %s; draining worker", signame)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_stop, sig.name)
        except NotImplementedError:  # pragma: no cover - Windows / some sandboxes
            # ``add_signal_handler`` is POSIX-only. On other platforms
            # container termination will simply kill the process.
            pass

    async def _await_stop() -> None:
        await stop_event.wait()
        await comp.worker.stop()
        # Close producer/consumer explicitly. In-memory sources are
        # no-ops here; Kafka source+sink release network resources.
        close_source = getattr(comp.source, "close", None)
        if callable(close_source):
            await close_source()
        close_sink = getattr(comp.sink, "close", None)
        if callable(close_sink):
            await close_sink()
        # A-P5: close the child dispatcher (Kafka producer) unless it IS the
        # in-memory bus already closed above as the sink. Compared via ``object``
        # so mypy doesn't reject the cross-protocol identity check.
        dispatcher_obj: object = comp.child_dispatcher
        if dispatcher_obj is not comp.sink:
            close_dispatcher = getattr(comp.child_dispatcher, "close", None)
            if callable(close_dispatcher):
                await close_dispatcher()

    log.info(
        "runtime-worker booted node_id=%s backend=%s in_memory=%s connectors=%s",
        comp.settings.node_id,
        comp.settings.bus_backend,
        comp.in_memory,
        ",".join(comp.settings.kafka_connectors) or "(none)",
    )

    await asyncio.gather(comp.worker.run_forever(), _await_stop())


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.check:
        # Skip plugin discovery so `--check` doesn't require a full
        # connector wheel to be installed in the image; a plain
        # composition proves settings load + bus construction succeed.
        comp = build_composition(discover_plugins=False)
        assert comp is not None
        return 0

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:  # pragma: no cover - interactive
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

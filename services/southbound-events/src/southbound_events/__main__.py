"""Runnable entry point for ``python -m southbound_events``.

Boots the ASGI app on env-configured host/port and runs the drain loop
as a background task alongside it. The HTTP surface is for operating the
consumer; the consumer is the point.

The loop runs even with no queue configured, where it polls an in-memory
source and idles. That keeps replayed events draining on the same path a
queued one takes, rather than a second path that only dev exercises.

``--check`` builds the app and exits, for container healthchecks and CI
import proof.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import AsyncIterator, Sequence

from fastapi import FastAPI

from southbound_events.app import create_app
from southbound_events.composition import build_seen, build_sink, build_source
from southbound_events.intake import EventIntake
from southbound_events.settings import Settings

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="southbound-events")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_SOUTHBOUND_EVENTS_HOST", "0.0.0.0"),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_SOUTHBOUND_EVENTS_PORT", "8093")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_SOUTHBOUND_EVENTS_LOG_LEVEL", "info"),
    )
    parser.add_argument("--check", action="store_true")
    return parser


async def drain_forever(intake: EventIntake, settings: Settings) -> None:
    """Poll until cancelled.

    An exception here must not kill the loop: a transient AWS or database
    failure should back off and retry, not end intake for the lifetime of
    the process.
    """
    while True:
        try:
            result = await intake.run_once(max_messages=settings.max_messages)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("drain failed; backing off")
            await asyncio.sleep(max(settings.idle_sleep_seconds, 1.0))
            continue
        if result.received == 0 and settings.idle_sleep_seconds:
            await asyncio.sleep(settings.idle_sleep_seconds)


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = Settings()
    source = build_source(settings)
    seen, engine = build_seen(settings)
    sink = build_sink(settings)

    @contextlib.asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:  # pragma: no cover
        task = asyncio.create_task(drain_forever(app.state.intake, settings))
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if engine is not None:
                await engine.dispose()

    app = create_app(
        settings=settings,
        source=source,
        seen=seen,
        sink=sink,
        lifespan=_lifespan,
    )

    if args.check:
        assert app is not None
        return 0

    import uvicorn  # noqa: PLC0415

    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

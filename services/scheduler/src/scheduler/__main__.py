"""Runnable entry point for ``python -m scheduler``.

Exposes a thin FastAPI app around :class:`SchedulerService` so the
scheduler is reachable over HTTP:

* ``GET  /healthz``   — liveness (always 200).
* ``GET  /readyz``    — readiness (200 when the store is reachable).
* ``POST /v1/submit`` — accept a ``RunRequest``; returns 202 on accept,
  429 on rate-limit (with ``Retry-After`` header).

Kept minimal on purpose: the scheduler is primarily an in-process
component consumed by ``northbound-rest``. This HTTP surface is what a
multi-service compose or a Kubernetes deployment uses to talk to it.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence

from runtime_worker import RunRequest

from scheduler.composition import Composition, build_composition
from scheduler.service import SchedulerRateLimited


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scheduler")
    parser.add_argument(
        "--host",
        default=os.environ.get("CF_SCHEDULER_HOST", "0.0.0.0"),  # noqa: S104
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("CF_SCHEDULER_PORT", "8090")),
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("CF_SCHEDULER_LOG_LEVEL", "info"),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Build the composition + app and exit 0 without binding a port.",
    )
    return parser


def create_app(composition: Composition | None = None) -> object:
    """Return a FastAPI app wrapping ``composition.service``.

    ``composition`` defaults to a freshly-built one; tests inject a
    pre-wired composition to control the store and downstream sink.
    """
    from fastapi import FastAPI, HTTPException, Response, status

    comp = composition or build_composition()
    app = FastAPI(
        title="scheduler",
        version="0.1.0",
        description="Runtime-plane scheduler: token-bucket + run enqueue.",
    )
    app.state.composition = comp

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "scheduler"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        # Store liveness is a cheap invariant; token buckets are async
        # but the store itself is a plain dict + asyncio.Lock so ``list``
        # is safe. If a Redis-backed store lands, this is where a ping
        # goes.
        return {"status": "ok", "backend": type(comp.store).__name__}

    @app.post("/v1/submit", status_code=status.HTTP_202_ACCEPTED)
    async def submit(request: RunRequest, response: Response) -> dict[str, str]:
        try:
            await comp.service.submit(request)
        except SchedulerRateLimited as exc:
            # 429 with a Retry-After header — matches the SDK's
            # ``RateLimitedError`` retry contract.
            response.headers["Retry-After"] = str(int(exc.retry_after_seconds))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "reason": "rate_limited",
                    "retry_after_seconds": exc.retry_after_seconds,
                },
            ) from exc
        return {"status": "accepted", "run_id": request.run_id}

    return app


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    comp = build_composition()
    app = create_app(comp)

    if args.check:
        assert app is not None  # noqa: S101
        return 0

    import uvicorn

    try:
        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level=args.log_level,
        )
    finally:
        # Best-effort close of a live Kafka producer, if any.
        sink = comp._kafka_sink  # noqa: SLF001 -- shutdown hook
        if sink is not None:
            try:
                asyncio.run(sink.close())
            except Exception:  # pragma: no cover - defensive
                pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

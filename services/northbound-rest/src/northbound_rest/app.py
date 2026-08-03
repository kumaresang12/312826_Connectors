"""FastAPI app factory + package version."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from cf_dlp import (
    PROFILE_STRICT,
    DlpProfile,
    RegexScanner,
    Scanner,
    install_dlp_middleware,
)
from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import FastAPI

from northbound_rest.dispatcher import (
    Dispatcher,
    MutableConnectionResolver,
)
from northbound_rest.registry import RunRegistry

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids hard SQLAlchemy dep
    from sqlalchemy.ext.asyncio import AsyncEngine


def create_app(
    *,
    dispatcher: Dispatcher,
    registry: RunRegistry,
    resolver: MutableConnectionResolver | None = None,
    engine: AsyncEngine | None = None,
    dlp_scanner: Scanner | None = None,
    dlp_profile_for: Callable[[str | None], DlpProfile] | None = None,
) -> FastAPI:
    """Build the northbound-rest FastAPI app.

    ``dispatcher`` and ``registry`` are required — this service has no
    offline default because it needs a scheduler and a connection
    resolver wired in from the composition root.

    ``resolver`` powers the ``/v1/connections`` admin router; when
    omitted it defaults to the dispatcher's own resolver so existing
    callers keep working. ``engine`` (when the SQL backend is active) is
    disposed on shutdown via the app lifespan.
    """

    configure_telemetry("northbound-rest")

    resolver = resolver or dispatcher.resolver

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(
        title="Connector Framework — Northbound REST",
        version="0.1.0",
        summary=(
            "Synchronous action dispatch surface. "
            "Wraps the scheduler with idempotency and run polling."
        ),
        lifespan=lifespan,
    )
    app.state.dispatcher = dispatcher
    app.state.registry = registry
    app.state.resolver = resolver

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "northbound-rest"}

    @app.get("/readyz", tags=["meta"])
    async def readyz() -> dict[str, Any]:
        # Dispatcher + registry are constructed at boot; if they were
        # None we would have failed already. The probe is cheap on purpose
        # — deep dependency checks belong on the scheduler/worker.
        return {"status": "ok"}

    # Import here to avoid circulars during module init.
    from northbound_rest.connections_router import router as connections_router
    from northbound_rest.routes import router

    app.include_router(router)
    app.include_router(connections_router)

    # ``ProblemDetail`` on every 4xx/5xx so the northbound REST wire
    # matches the control plane's error shape (the console consumes
    # both through the same generated client).
    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name="northbound-rest")

    # Phase 12 (P-16): opt-in inline DLP on JSON responses. When the
    # caller does not wire a scanner + profile resolver, we skip the
    # middleware entirely so tests and dev environments stay fast.
    if dlp_scanner is not None or dlp_profile_for is not None:
        scanner = dlp_scanner or RegexScanner()
        resolver = dlp_profile_for or (lambda _t: PROFILE_STRICT)
        install_dlp_middleware(
            app,
            scanner=scanner,
            profile_for=resolver,
        )

    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    return app


__all__ = ["create_app"]

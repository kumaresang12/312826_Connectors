"""FastAPI app exposing the internal publish endpoint + health.

This surface is *internal* — it's what runtime-workers call after a
successful capability run to fan out an ``EventEnvelope`` onto the
tenant-facing bus. External tenants consume from Kafka (or the future
webhook plane) rather than polling here.

Two endpoints:

- ``POST /v1/events/publish`` — accepts an ``EventEnvelope`` body,
  publishes it, returns 202 on success. Idempotent under a repeated
  ``Idempotency-Key`` header: the second attempt with the same key is
  a no-op returning 200.
- ``GET /v1/events/health`` — liveness/readiness. Returns the bus
  implementation name and whether it's open.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from cf_core.events import EventEnvelope
from cf_http import install_problem_detail_handler
from cf_telemetry import (
    EVENTS_PUBLISHED,
    current_trace_id,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from cf_telemetry import (
    configure as configure_telemetry,
)
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pydantic import BaseModel

from northbound_events.bus import EventBus, tenant_events_topic
from northbound_events.composition import build_bus, build_results_bridge
from northbound_events.consumer import InMemorySeenStore, SeenStore
from northbound_events.results_bridge import bridge_lifespan
from northbound_events.settings import Settings


class PublishResponse(BaseModel):
    """Result of a ``POST /v1/events/publish`` call."""

    status: str
    envelope_id: str
    duplicate: bool = False


class HealthResponse(BaseModel):
    bus: str
    open: bool
    #: False when outbound run outcomes are not being republished as
    #: tenant events — the plane then only carries inbound vendor events.
    results_bridge: bool = False


def create_app(
    *,
    settings: Settings | None = None,
    bus: EventBus | None = None,
    seen: SeenStore | None = None,
) -> FastAPI:
    """Build the ASGI app.

    Everything can be passed in explicitly so tests wire an
    ``InMemoryEventBus`` + ``InMemorySeenStore`` without touching env
    vars. When ``bus`` is omitted the composition root picks one from
    the environment, so ``CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS`` takes
    effect no matter who builds the app.
    """
    settings = settings if settings is not None else Settings()
    # ``or`` would be wrong here: ``InMemorySeenStore`` defines ``__len__``,
    # so an empty store evaluates as falsy and would be replaced by a
    # fresh one — losing the caller's reference. Explicit ``is None``
    # checks avoid that subtle rebinding.
    owns_bus = bus is None
    bus = bus if bus is not None else build_bus(settings)
    seen = seen if seen is not None else InMemorySeenStore(
        capacity=settings.seen_store_capacity
    )
    # Bind for the closure below; ``bus`` is rebound by the DI helpers.
    owned_bus = bus if owns_bus else None

    configure_telemetry("northbound-events")

    results_bridge = build_results_bridge(settings, bus)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:  # pragma: no cover
        """Run the results bridge alongside the API, then clean up.

        The bus is closed only if we built it — an injected bus belongs
        to the caller, who may still be using it after the app goes away.
        """
        async with bridge_lifespan(results_bridge):
            try:
                yield
            finally:
                if owned_bus is not None:
                    await owned_bus.close()

    app = FastAPI(
        title="northbound-events",
        version="0.1.0",
        description="Async northbound event fan-out.",
        lifespan=_lifespan,
    )
    # Stash on state so the route handlers can grab them via Depends
    # without closing over module globals — makes multi-app test setups
    # trivial.
    app.state.bus = bus
    app.state.seen = seen
    app.state.settings = settings

    def get_bus(request: Request) -> EventBus:
        return request.app.state.bus  # type: ignore[no-any-return]

    def get_seen(request: Request) -> SeenStore:
        return request.app.state.seen  # type: ignore[no-any-return]

    @app.get("/v1/events/health", response_model=HealthResponse)
    async def health(
        bus: EventBus = Depends(get_bus),  # noqa: B008 - FastAPI DI convention
    ) -> HealthResponse:
        # ``_closed`` isn't part of the Protocol — we probe defensively.
        is_open = not getattr(bus, "_closed", False)
        return HealthResponse(
            bus=type(bus).__name__,
            open=is_open,
            results_bridge=results_bridge is not None,
        )

    @app.post(
        "/v1/events/publish",
        response_model=PublishResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def publish(
        envelope: EventEnvelope,
        bus: EventBus = Depends(get_bus),  # noqa: B008
        seen: SeenStore = Depends(get_seen),  # noqa: B008
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> PublishResponse:
        # Precedence: header wins over body. This lets the caller's
        # gateway inject a key without rewriting the envelope.
        key = idempotency_key or envelope.idempotency_key

        if key is not None and await seen.seen(key):
            # Same behaviour as the REST plane: idempotent replay is a
            # non-error, and we surface ``duplicate=True`` so the
            # caller can log it.
            return PublishResponse(
                status="duplicate",
                envelope_id=envelope.id,
                duplicate=True,
            )

        # Stamp the envelope with the caller's trace id if it doesn't
        # already carry one — lets downstream webhooks / consumers
        # chain onto the trace the publisher was working under.
        if envelope.trace_id is None:
            tid = current_trace_id()
            if tid is not None:
                envelope = envelope.model_copy(update={"trace_id": tid})

        try:
            await bus.publish(envelope)
        except RuntimeError as exc:
            # ``RuntimeError`` from the bus means "closed" — that's a
            # 503, not a 500: retryable on the caller.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

        if key is not None:
            await seen.remember(key)

        EVENTS_PUBLISHED.labels(
            "northbound-events",
            tenant_events_topic(envelope.tenant_id, envelope.connector),
        ).inc()

        return PublishResponse(status="accepted", envelope_id=envelope.id)

    install_asgi_middleware(app, service_name="northbound-events")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    # Uniform ``ProblemDetail`` for every 4xx/5xx (idempotency clashes,
    # bad body, etc.) so the wire matches the console gateway.
    install_problem_detail_handler(app)

    return app


__all__ = ["HealthResponse", "PublishResponse", "create_app"]

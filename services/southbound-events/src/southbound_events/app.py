"""FastAPI surface for southbound-events.

This service is a queue consumer, not a receiver: ServiceNow never talks
to it, and there is deliberately no endpoint that accepts vendor traffic.
The inbound edge lives in the client's AWS account (API Gateway ->
EventBridge -> SQS), which is what keeps event data in-region and puts
authentication under the client's control.

What the HTTP surface is for is operating the consumer:

- ``GET  /v1/inbound/health`` — liveness/readiness plus which source and
  seen-store the process actually wired.
- ``POST /v1/inbound/drain``  — run one drain and report the tally. Lets a
  scheduler drive intake, and gives an operator a way to make progress
  visible on demand.
- ``POST /v1/inbound/replay`` — inject one event directly, bypassing the
  queue. The manual path for an event that reached the DLQ.
"""

from __future__ import annotations

from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
)
from cf_telemetry import (
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, Request, status
from pydantic import BaseModel, Field
from starlette.types import Lifespan

from southbound_events.dedup import InMemorySeenStore, SeenStore
from southbound_events.intake import EventIntake, EventSink, IntakeResult
from southbound_events.models import InboundMessage
from southbound_events.settings import Settings
from southbound_events.sinks import RecordingSink
from southbound_events.source import EventSource, InMemoryEventSource


class HealthResponse(BaseModel):
    source: str
    seen_store: str
    tenant: str
    connection_id: str


class DrainResponse(BaseModel):
    received: int = 0
    delivered: int = 0
    duplicates: int = 0
    failed: int = 0
    skipped: int = 0

    @classmethod
    def of(cls, result: IntakeResult) -> DrainResponse:
        return cls(
            received=result.received,
            delivered=result.delivered,
            duplicates=result.duplicates,
            failed=result.failed,
            skipped=result.skipped,
        )


class ReplayRequest(BaseModel):
    """One event to push through the pipeline by hand."""

    event: dict[str, object] = Field(default_factory=dict)
    message_id: str = Field(default="manual-replay", min_length=1, max_length=256)


def create_app(
    *,
    settings: Settings | None = None,
    source: EventSource | None = None,
    seen: SeenStore | None = None,
    sink: EventSink | None = None,
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    """Build the ASGI app.

    Everything is injectable so tests wire an in-memory source, store,
    and sink without env vars or AWS. The defaults are the same in-memory
    trio, which makes the service runnable locally but is not a
    production configuration — see ``settings.database_url``.

    ``lifespan`` is how the entry point attaches the background drain
    loop. It stays a parameter rather than something this module owns so
    tests get an app that serves requests without a poller running
    underneath them.
    """
    settings = settings if settings is not None else Settings()
    # Attribution cannot be inferred: an inbound event carries no tenant
    # marker we are willing to trust, so it comes from the queue we were
    # pointed at. Refuse to boot without it rather than discover the gap
    # when the first real event fails envelope validation hours later.
    if not settings.tenant or not settings.connection_id:
        raise ValueError(
            "tenant and connection_id are required (CF_SOUTHBOUND_TENANT / "
            "CF_SOUTHBOUND_CONNECTION_ID): inbound events are attributed to "
            "the connection whose queue they came from"
        )
    source = source if source is not None else InMemoryEventSource()
    # ``or`` would be wrong here: both in-memory defaults define
    # ``__len__``, so an empty one is falsy and would be silently
    # replaced, losing the caller's reference.
    seen = (
        seen
        if seen is not None
        else InMemorySeenStore(capacity=settings.seen_store_capacity)
    )
    sink = sink if sink is not None else RecordingSink()

    configure_telemetry("southbound-events")

    app = FastAPI(
        title="southbound-events",
        version="0.1.0",
        description="Inbound vendor event intake.",
        lifespan=lifespan,
    )
    intake = EventIntake(
        source=source,
        seen=seen,
        sink=sink,
        tenant=settings.tenant,
        connection_id=settings.connection_id,
    )
    app.state.source = source
    app.state.seen = seen
    app.state.sink = sink
    app.state.intake = intake
    app.state.settings = settings

    def get_intake(request: Request) -> EventIntake:
        return request.app.state.intake  # type: ignore[no-any-return]

    @app.get("/v1/inbound/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            source=type(source).__name__,
            seen_store=type(seen).__name__,
            tenant=settings.tenant,
            connection_id=settings.connection_id,
        )

    @app.post(
        "/v1/inbound/drain",
        response_model=DrainResponse,
        status_code=status.HTTP_200_OK,
    )
    async def drain(
        intake: EventIntake = Depends(get_intake),  # noqa: B008 - FastAPI DI convention
    ) -> DrainResponse:
        result = await intake.run_once(max_messages=settings.max_messages)
        return DrainResponse.of(result)

    @app.post(
        "/v1/inbound/replay",
        response_model=DrainResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def replay(
        body: ReplayRequest,
        intake: EventIntake = Depends(get_intake),  # noqa: B008
    ) -> DrainResponse:
        # Takes the identical dedup and delivery path as a queued event —
        # including dedup, which is usually what an operator re-driving a
        # DLQ message is relying on. Nothing is acked: this event never
        # came off the queue, so there is no receipt to settle.
        message = InboundMessage(message_id=body.message_id, body=dict(body.event))
        outcome = await intake.ingest_one(message, ack=False)
        return DrainResponse.of(
            IntakeResult(
                received=1,
                delivered=int(outcome == "delivered"),
                duplicates=int(outcome == "duplicate"),
                skipped=int(outcome == "skipped"),
            )
        )

    install_asgi_middleware(app, service_name="southbound-events")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    install_problem_detail_handler(app)

    return app


__all__ = ["DrainResponse", "HealthResponse", "ReplayRequest", "create_app"]

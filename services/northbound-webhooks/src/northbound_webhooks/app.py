"""FastAPI admin surface for northbound-webhooks.

Endpoints:

- ``POST   /v1/webhooks/subscriptions``          — create
- ``GET    /v1/webhooks/subscriptions``          — list
- ``GET    /v1/webhooks/subscriptions/{id}``     — read one
- ``DELETE /v1/webhooks/subscriptions/{id}``     — remove
- ``GET    /v1/webhooks/dead-letter``            — list DLQ entries
- ``GET    /v1/webhooks/health``                 — readiness

The response shapes deliberately hide the shared secret on **read**
(``SubscriptionView``) but return it **once** on **create**
(``SubscriptionCreated``). This matches how every mature webhook API
handles secrets (Stripe, GitHub, Slack) and keeps the store from
becoming a secret-exfiltration endpoint.
"""

from __future__ import annotations

import logging
import secrets as py_secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
)
from cf_telemetry import (
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field, HttpUrl

from northbound_webhooks.consumer import build_delivery_consumer, delivery_lifespan
from northbound_webhooks.models import DeliveryRecord, Subscription
from northbound_webhooks.settings import Settings
from northbound_webhooks.store import (
    DeadLetterSink,
    InMemoryDeadLetterSink,
    InMemorySubscriptionStore,
    SubscriptionStore,
)


class SubscriptionCreate(BaseModel):
    """Body accepted by ``POST /v1/webhooks/subscriptions``.

    ``secret`` is optional: when omitted the server generates a
    256-bit token (URL-safe base64). Callers that want to rotate a
    known secret can supply their own.
    """

    tenant_id: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    url: HttpUrl
    connector: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$",
    )
    capability: str | None = Field(default=None, min_length=1, max_length=64)
    secret: str | None = Field(default=None, min_length=32, max_length=256)


class SubscriptionView(BaseModel):
    """Read-side view. Never carries the secret."""

    id: str
    tenant_id: str
    url: HttpUrl
    connector: str | None
    capability: str | None
    active: bool

    @classmethod
    def from_model(cls, sub: Subscription) -> SubscriptionView:
        return cls(
            id=sub.id,
            tenant_id=sub.tenant_id,
            url=sub.url,
            connector=sub.connector,
            capability=sub.capability,
            active=sub.active,
        )


class SubscriptionCreated(SubscriptionView):
    """Create response — includes the raw secret exactly once."""

    secret: str


class HealthResponse(BaseModel):
    store: str
    subscriptions: int
    dead_letter_size: int
    #: False when no bus is configured — subscriptions exist but nothing
    #: will ever be delivered. Surfaced so a misconfiguration is visible
    #: from a health probe instead of only from silence.
    delivery_consumer: bool = False


log = logging.getLogger(__name__)


def _generate_secret() -> str:
    """256-bit URL-safe secret. ``secrets.token_urlsafe(32)`` is 43 chars."""
    return py_secrets.token_urlsafe(32)


def create_app(
    *,
    settings: Settings | None = None,
    store: SubscriptionStore | None = None,
    dead_letter: DeadLetterSink | None = None,
) -> FastAPI:
    """Build the admin ASGI app.

    Everything is DI'd so tests (and multi-tenant harnesses) can share
    a store between the admin surface and the delivery worker without
    globals.
    """
    settings = settings if settings is not None else Settings()
    # Explicit ``is None`` — same rationale as northbound-events:
    # ``InMemorySubscriptionStore`` might grow ``__len__`` later and
    # go falsy when empty.
    engine = None
    if store is None:
        if settings.database_url:
            # Lazy import: the SQL backend (and its driver) is an
            # optional extra. Only reach for it when a URL is configured
            # so the in-memory path never needs SQLAlchemy installed.
            from northbound_webhooks.db.store import build_sql_store

            store, engine = build_sql_store(settings.database_url)
        else:
            store = InMemorySubscriptionStore()
    dead_letter = (
        dead_letter
        if dead_letter is not None
        else InMemoryDeadLetterSink(capacity=settings.dead_letter_capacity)
    )

    configure_telemetry("northbound-webhooks")

    delivery_consumer = build_delivery_consumer(
        settings=settings, store=store, dead_letter=dead_letter
    )
    if delivery_consumer is None:
        log.warning(
            "webhook delivery consumer disabled: no CF_WEBHOOKS_KAFKA_BOOTSTRAP_"
            "SERVERS configured. Subscriptions can be managed but no event "
            "will ever be delivered."
        )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:  # pragma: no cover
        """Run the delivery loop alongside the admin API, then clean up.

        Co-hosting the consumer in this process keeps the deployment to
        one container and lets the loop share the subscription store the
        admin routes write to — a new subscription is live immediately,
        with no cache to invalidate.

        Disposes the SQL engine on shutdown (no-op for the in-memory
        store) so asyncpg doesn't leak connections.
        """
        async with delivery_lifespan(delivery_consumer):
            try:
                yield
            finally:
                if engine is not None:
                    await engine.dispose()

    app = FastAPI(
        title="northbound-webhooks",
        version="0.1.0",
        description="Outbound HMAC-signed webhook delivery.",
        lifespan=_lifespan,
    )
    app.state.store = store
    app.state.dead_letter = dead_letter
    app.state.settings = settings
    app.state.engine = engine

    def get_store(request: Request) -> SubscriptionStore:
        return request.app.state.store  # type: ignore[no-any-return]

    def get_dlq(request: Request) -> DeadLetterSink:
        return request.app.state.dead_letter  # type: ignore[no-any-return]

    @app.get("/v1/webhooks/health", response_model=HealthResponse)
    async def health(
        store: SubscriptionStore = Depends(get_store),  # noqa: B008
        dlq: DeadLetterSink = Depends(get_dlq),  # noqa: B008
    ) -> HealthResponse:
        subs = await store.list_all()
        dl = await dlq.list_all()
        return HealthResponse(
            store=type(store).__name__,
            subscriptions=len(subs),
            dead_letter_size=len(dl),
            delivery_consumer=delivery_consumer is not None,
        )

    @app.post(
        "/v1/webhooks/subscriptions",
        response_model=SubscriptionCreated,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_subscription(
        body: SubscriptionCreate,
        store: SubscriptionStore = Depends(get_store),  # noqa: B008
    ) -> SubscriptionCreated:
        secret = body.secret if body.secret is not None else _generate_secret()
        # Build the model — Pydantic will run every validator here so
        # a bad URL/tenant is a 422 before we touch the store.
        sub = Subscription(
            tenant_id=body.tenant_id,
            url=body.url,
            connector=body.connector,
            capability=body.capability,
            secret=secret,
        )
        try:
            await store.add(sub)
        except ValueError as exc:
            # Only happens on an id collision — vanishingly unlikely,
            # but a 409 is the right HTTP shape.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=str(exc)
            ) from exc
        return SubscriptionCreated(
            id=sub.id,
            tenant_id=sub.tenant_id,
            url=sub.url,
            connector=sub.connector,
            capability=sub.capability,
            active=sub.active,
            secret=sub.secret,
        )

    @app.get(
        "/v1/webhooks/subscriptions",
        response_model=list[SubscriptionView],
    )
    async def list_subscriptions(
        store: SubscriptionStore = Depends(get_store),  # noqa: B008
    ) -> list[SubscriptionView]:
        subs = await store.list_all()
        return [SubscriptionView.from_model(s) for s in subs]

    @app.get(
        "/v1/webhooks/subscriptions/{subscription_id}",
        response_model=SubscriptionView,
    )
    async def get_subscription(
        subscription_id: str,
        store: SubscriptionStore = Depends(get_store),  # noqa: B008
    ) -> SubscriptionView:
        sub = await store.get(subscription_id)
        if sub is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return SubscriptionView.from_model(sub)

    @app.delete(
        "/v1/webhooks/subscriptions/{subscription_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def delete_subscription(
        subscription_id: str,
        store: SubscriptionStore = Depends(get_store),  # noqa: B008
    ) -> None:
        if not await store.delete(subscription_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    @app.get("/v1/webhooks/dead-letter", response_model=list[DeliveryRecord])
    async def list_dead_letter(
        dlq: DeadLetterSink = Depends(get_dlq),  # noqa: B008
    ) -> list[DeliveryRecord]:
        return await dlq.list_all()

    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name="northbound-webhooks")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    return app


__all__ = [
    "HealthResponse",
    "SubscriptionCreate",
    "SubscriptionCreated",
    "SubscriptionView",
    "create_app",
]

"""Bridges the event bus to webhook delivery.

:class:`~northbound_webhooks.worker.DeliveryWorker` knows how to sign
and deliver one envelope, with retries and a DLQ, but it is not a loop —
something has to feed it. That something is here: a consumer that
subscribes to every tenant's event topic and hands each envelope to the
worker.

Without this the webhook plane is inert. Subscriptions can be created
and listed, and events can be published, but the two never meet.

Failure handling
----------------
A handler exception propagates out of the consumer loop on purpose. On
Kafka that leaves the offset uncommitted, so the envelope is redelivered
rather than silently dropped — the right call when the failure is a
subscription-store outage. :func:`run_forever` is the supervisor that
turns that crash into a backoff-and-resubscribe.

Note that a *delivery* failure is not a handler exception: the worker
absorbs those into retries and the dead-letter sink, so a subscriber
being down never stalls the stream for other subscribers.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from cf_core.events import EventEnvelope
from northbound_events.bus import AiokafkaEventBus, EventBus
from northbound_events.consumer import (
    IdempotentConsumer,
    InMemorySeenStore,
    SeenStore,
)

from northbound_webhooks.settings import Settings
from northbound_webhooks.store import DeadLetterSink, SubscriptionStore
from northbound_webhooks.worker import DeliveryWorker, Transport, httpx_transport

log = logging.getLogger(__name__)

#: Backoff bounds for :func:`run_forever` when the consumer loop dies.
_RESTART_DELAY_BASE_SECONDS = 1.0
_RESTART_DELAY_MAX_SECONDS = 30.0


class DeliveryConsumer:
    """Feeds every published envelope to a :class:`DeliveryWorker`."""

    __slots__ = ("_consumer", "_group", "_worker")

    def __init__(
        self,
        *,
        bus: EventBus,
        worker: DeliveryWorker,
        group: str,
        seen: SeenStore | None = None,
    ) -> None:
        self._worker = worker
        self._group = group
        # Dedup here is a cheap guard against broker-level replay. It is
        # in-memory and therefore restart-scoped; receivers still get
        # ``X-CF-Event-Id`` and are expected to dedupe on it, which is
        # the only dedup that survives a redeploy.
        self._consumer = IdempotentConsumer(
            bus, seen=seen if seen is not None else InMemorySeenStore()
        )

    async def run(self, *, max_events: int | None = None) -> int:
        """Consume until the bus closes or ``max_events`` is reached.

        Returns the number of envelopes handled — envelopes, not
        deliveries; one envelope can fan out to many subscriptions or
        to none.
        """
        return await self._consumer.run_all(
            group=self._group,
            handler=self._handle,
            max_events=max_events,
        )

    async def _handle(self, envelope: EventEnvelope) -> None:
        records = await self._worker.deliver_envelope(envelope)
        if not records:
            # Very common and not a problem: most events have no
            # subscriber. Debug so it doesn't drown the log.
            log.debug(
                "no webhook subscription matched event=%s tenant=%s connector=%s",
                envelope.id,
                envelope.tenant_id,
                envelope.connector,
            )
            return
        log.info(
            "webhook fan-out event=%s tenant=%s connector=%s deliveries=%d",
            envelope.id,
            envelope.tenant_id,
            envelope.connector,
            len(records),
        )


def build_delivery_consumer(
    *,
    settings: Settings,
    store: SubscriptionStore,
    dead_letter: DeadLetterSink,
    bus: EventBus | None = None,
    transport: Transport | None = None,
) -> DeliveryConsumer | None:
    """Assemble the consumer, or return ``None`` if it can't run.

    ``None`` means no bus is configured. That is a legitimate mode — the
    admin API alone is useful in tests and in a single-node dev stack —
    so it is not an error, but the caller should say so out loud.
    """
    if bus is None:
        if not settings.kafka_bootstrap_servers:
            return None
        bus = AiokafkaEventBus(bootstrap_servers=settings.kafka_bootstrap_servers)

    worker = DeliveryWorker(
        store=store,
        dead_letter=dead_letter,
        transport=transport if transport is not None else httpx_transport,
        settings=settings,
    )
    return DeliveryConsumer(
        bus=bus,
        worker=worker,
        group=settings.delivery_group_id,
        seen=InMemorySeenStore(capacity=settings.seen_store_capacity),
    )


async def run_forever(
    consumer: DeliveryConsumer,
    *,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    max_restarts: int | None = None,
) -> None:
    """Supervise ``consumer``, restarting it with backoff after a crash.

    ``max_restarts`` bounds the loop for tests; production leaves it
    ``None`` and relies on task cancellation at shutdown.
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    restarts = 0
    while True:
        try:
            await consumer.run()
            # A clean return means the bus closed — we're shutting down.
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("webhook delivery consumer crashed; restarting")

        if max_restarts is not None and restarts >= max_restarts:
            return
        delay = min(
            _RESTART_DELAY_MAX_SECONDS,
            _RESTART_DELAY_BASE_SECONDS * (2**restarts),
        )
        restarts += 1
        await sleep_fn(delay)


@asynccontextmanager
async def delivery_lifespan(
    consumer: DeliveryConsumer | None,
) -> AsyncIterator[None]:
    """Run ``consumer`` in the background for the duration of the block.

    A ``None`` consumer is a valid no-op so the caller doesn't have to
    branch on whether a bus was configured.
    """
    if consumer is None:
        yield
        return

    task = asyncio.create_task(run_forever(consumer), name="webhook-delivery")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


__all__ = [
    "DeliveryConsumer",
    "build_delivery_consumer",
    "delivery_lifespan",
    "run_forever",
]

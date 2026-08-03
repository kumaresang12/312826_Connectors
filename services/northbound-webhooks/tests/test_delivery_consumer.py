"""The loop that connects the event bus to webhook delivery.

``DeliveryWorker`` was always able to deliver an envelope, but nothing
called it: no consumer existed, so a subscription could be created and
would never fire. These tests pin the missing link — an envelope
published on the bus reaches the subscriber's URL — plus the failure
behaviour that keeps the loop alive.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from cf_core.events import EventEnvelope
from httpx import ASGITransport, AsyncClient
from northbound_events import InMemoryEventBus
from northbound_webhooks import (
    InMemoryDeadLetterSink,
    InMemorySubscriptionStore,
    Settings,
    Subscription,
    create_app,
)
from northbound_webhooks.consumer import (
    DeliveryConsumer,
    build_delivery_consumer,
    run_forever,
)
from northbound_webhooks.worker import DeliveryWorker, TransportResponse


def _envelope(**overrides: object) -> EventEnvelope:
    defaults: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "servicenow",
        "capability": "ingest_events",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC),
        "payload": {"number": "INC0099002"},
    }
    defaults.update(overrides)
    return EventEnvelope(**defaults)


def _consumer(
    bus: InMemoryEventBus,
    store: InMemorySubscriptionStore,
    dead_letter: InMemoryDeadLetterSink,
    settings: Settings,
    transport,
) -> DeliveryConsumer:
    worker = DeliveryWorker(
        store=store,
        dead_letter=dead_letter,
        transport=transport,
        settings=settings,
        sleep=lambda _d: asyncio.sleep(0),
    )
    return DeliveryConsumer(bus=bus, worker=worker, group="test")


@pytest.mark.asyncio
class TestEndToEnd:
    async def test_published_event_reaches_the_subscriber(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
    ) -> None:
        await store.add(
            Subscription(
                tenant_id="acme",
                url="https://example.test/hook",  # type: ignore[arg-type]
                connector="servicenow",
                capability=None,
                secret="s" * 40,
            )
        )
        calls: list[tuple[str, bytes]] = []

        async def transport(url, body, headers, timeout):
            calls.append((url, body))
            return TransportResponse(200)

        bus = InMemoryEventBus()
        consumer = _consumer(bus, store, dead_letter, settings, transport)

        task = asyncio.create_task(consumer.run(max_events=1))
        await asyncio.sleep(0.05)
        await bus.publish(_envelope())
        handled = await asyncio.wait_for(task, timeout=1.0)

        assert handled == 1
        assert len(calls) == 1
        assert calls[0][0] == "https://example.test/hook"
        assert b"INC0099002" in calls[0][1]

    async def test_event_with_no_subscriber_is_a_no_op(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
    ) -> None:
        async def transport(url, body, headers, timeout):
            raise AssertionError("no subscription should have matched")

        bus = InMemoryEventBus()
        consumer = _consumer(bus, store, dead_letter, settings, transport)

        task = asyncio.create_task(consumer.run(max_events=1))
        await asyncio.sleep(0.05)
        await bus.publish(_envelope())

        assert await asyncio.wait_for(task, timeout=1.0) == 1

    async def test_a_failing_subscriber_does_not_stall_the_stream(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
    ) -> None:
        """Delivery failure is the worker's problem, not the loop's."""
        await store.add(
            Subscription(
                tenant_id="acme",
                url="https://down.test/hook",  # type: ignore[arg-type]
                connector="servicenow",
                capability=None,
                secret="s" * 40,
            )
        )

        async def transport(url, body, headers, timeout):
            raise ConnectionError("subscriber is down")

        bus = InMemoryEventBus()
        consumer = _consumer(bus, store, dead_letter, settings, transport)

        task = asyncio.create_task(consumer.run(max_events=2))
        await asyncio.sleep(0.05)
        await bus.publish(_envelope(idempotency_key="a"))
        await bus.publish(_envelope(idempotency_key="b"))

        assert await asyncio.wait_for(task, timeout=2.0) == 2
        assert len(await dead_letter.list_all()) == 2

    async def test_events_are_deduped_before_delivery(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
    ) -> None:
        await store.add(
            Subscription(
                tenant_id="acme",
                url="https://example.test/hook",  # type: ignore[arg-type]
                connector="servicenow",
                capability=None,
                secret="s" * 40,
            )
        )
        calls: list[str] = []

        async def transport(url, body, headers, timeout):
            calls.append(url)
            return TransportResponse(200)

        bus = InMemoryEventBus()
        consumer = _consumer(bus, store, dead_letter, settings, transport)

        task = asyncio.create_task(consumer.run(max_events=1))
        await asyncio.sleep(0.05)
        await bus.publish(_envelope(idempotency_key="dup"))
        await bus.publish(_envelope(idempotency_key="dup"))

        await asyncio.wait_for(task, timeout=1.0)
        assert len(calls) == 1


class TestConstruction:
    def test_no_bus_configured_yields_no_consumer(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
    ) -> None:
        built = build_delivery_consumer(
            settings=Settings(),
            store=store,
            dead_letter=dead_letter,
        )
        assert built is None

    def test_kafka_configured_yields_a_consumer(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
    ) -> None:
        built = build_delivery_consumer(
            settings=Settings(kafka_bootstrap_servers="kafka:9092"),
            store=store,
            dead_letter=dead_letter,
        )
        assert isinstance(built, DeliveryConsumer)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("bootstrap", "expected"), [(None, False), ("kafka:9092", True)])
    async def test_health_reports_whether_delivery_can_happen(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        bootstrap: str | None,
        expected: bool,
    ) -> None:
        """An inert webhook plane should be visible, not silent."""
        app = create_app(
            settings=Settings(kafka_bootstrap_servers=bootstrap),
            store=store,
            dead_letter=dead_letter,
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/v1/webhooks/health")

        assert response.status_code == 200
        assert response.json()["delivery_consumer"] is expected


@pytest.mark.asyncio
class TestSupervision:
    async def test_crash_is_retried_with_backoff(self) -> None:
        attempts = 0

        class Crashing:
            async def run(self, *, max_events: int | None = None) -> int:
                nonlocal attempts
                attempts += 1
                raise RuntimeError("bus went away")

        delays: list[float] = []

        async def fake_sleep(delay: float) -> None:
            delays.append(delay)

        await run_forever(
            Crashing(),  # type: ignore[arg-type]
            sleep=fake_sleep,
            max_restarts=3,
        )

        assert attempts == 4
        # Exponential, and bounded.
        assert delays == [1.0, 2.0, 4.0]

    async def test_clean_return_stops_the_supervisor(self) -> None:
        calls = 0

        class Finishing:
            async def run(self, *, max_events: int | None = None) -> int:
                nonlocal calls
                calls += 1
                return 0

        await run_forever(Finishing())  # type: ignore[arg-type]
        assert calls == 1

    async def test_cancellation_propagates(self) -> None:
        class Hanging:
            async def run(self, *, max_events: int | None = None) -> int:
                await asyncio.sleep(10)
                return 0

        task = asyncio.create_task(run_forever(Hanging()))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

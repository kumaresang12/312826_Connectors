"""Bus selection and cross-tenant fan-out.

The regression these guard against is specific: ``create_app`` used to
hard-code an in-memory bus and never read
``CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS``, so a fully configured deployment
still published into a process-local list. Every test here asserts that
the configured backend is the one actually built.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime

import pytest
from cf_core.events import EventEnvelope
from northbound_events import (
    AiokafkaEventBus,
    IdempotentConsumer,
    InMemoryEventBus,
    InMemorySeenStore,
    Settings,
    build_bus,
)
from northbound_events.app import create_app
from northbound_events.bus import EVENTS_TOPIC_PATTERN, tenant_events_topic


def _envelope(**overrides: object) -> EventEnvelope:
    defaults: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "servicenow",
        "capability": "ingest_events",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC),
        "payload": {},
    }
    defaults.update(overrides)
    return EventEnvelope(**defaults)


class TestBusSelection:
    def test_kafka_url_builds_the_kafka_bus(self) -> None:
        bus = build_bus(Settings(kafka_bootstrap_servers="kafka:9092"))
        assert isinstance(bus, AiokafkaEventBus)

    def test_unset_falls_back_to_memory(self) -> None:
        assert isinstance(build_bus(Settings()), InMemoryEventBus)

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_is_treated_as_unset(self, value: str) -> None:
        bus = build_bus(Settings(kafka_bootstrap_servers=value))
        assert isinstance(bus, InMemoryEventBus)

    def test_app_honours_the_configured_backend(self) -> None:
        """The bug: the app ignored settings and always went in-memory."""
        app = create_app(settings=Settings(kafka_bootstrap_servers="kafka:9092"))
        assert isinstance(app.state.bus, AiokafkaEventBus)

    def test_injected_bus_still_wins(self) -> None:
        bus = InMemoryEventBus()
        app = create_app(settings=Settings(kafka_bootstrap_servers="kafka:9092"), bus=bus)
        assert app.state.bus is bus


class TestTopicPattern:
    @pytest.mark.parametrize(
        ("tenant", "connector"),
        [("acme", "servicenow"), ("acme-eu", "aws-s3"), ("t", "github")],
    )
    def test_pattern_matches_every_topic_we_produce(self, tenant: str, connector: str) -> None:
        topic = tenant_events_topic(tenant, connector)
        assert re.match(EVENTS_TOPIC_PATTERN, topic) is not None

    def test_pattern_does_not_match_other_planes(self) -> None:
        for topic in ("cf.runs.servicenow", "cf.results.servicenow", "cf.events."):
            assert re.match(EVENTS_TOPIC_PATTERN, topic) is None


@pytest.mark.asyncio
class TestFanout:
    async def test_receives_every_tenant_and_connector(self) -> None:
        bus = InMemoryEventBus()
        received: list[EventEnvelope] = []

        async def drain() -> None:
            async for envelope in bus.subscribe_all(group="g"):
                received.append(envelope)
                if len(received) == 3:
                    break

        task = asyncio.create_task(drain())
        await asyncio.sleep(0.05)

        await bus.publish(_envelope(tenant_id="acme", connector="servicenow"))
        await bus.publish(_envelope(tenant_id="beta", connector="github"))
        await bus.publish(_envelope(tenant_id="acme", connector="aws-s3"))

        await asyncio.wait_for(task, timeout=1.0)
        assert {(e.tenant_id, e.connector) for e in received} == {
            ("acme", "servicenow"),
            ("beta", "github"),
            ("acme", "aws-s3"),
        }

    async def test_each_group_gets_its_own_copy(self) -> None:
        bus = InMemoryEventBus()
        a: list[EventEnvelope] = []
        b: list[EventEnvelope] = []

        async def drain(sink: list[EventEnvelope], group: str) -> None:
            async for envelope in bus.subscribe_all(group=group):
                sink.append(envelope)
                break

        tasks = [
            asyncio.create_task(drain(a, "group-a")),
            asyncio.create_task(drain(b, "group-b")),
        ]
        await asyncio.sleep(0.05)
        await bus.publish(_envelope())
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)

        assert len(a) == 1
        assert len(b) == 1

    async def test_per_tenant_subscribers_are_unaffected(self) -> None:
        """Fan-out must not steal from, or duplicate into, tenant streams."""
        bus = InMemoryEventBus()
        scoped: list[EventEnvelope] = []
        broad: list[EventEnvelope] = []

        async def drain_scoped() -> None:
            async for envelope in bus.subscribe(
                group="g", tenant_id="acme", connector="servicenow"
            ):
                scoped.append(envelope)
                break

        async def drain_broad() -> None:
            async for envelope in bus.subscribe_all(group="g"):
                broad.append(envelope)
                if len(broad) == 2:
                    break

        tasks = [asyncio.create_task(drain_scoped()), asyncio.create_task(drain_broad())]
        await asyncio.sleep(0.05)
        await bus.publish(_envelope(tenant_id="acme", connector="servicenow"))
        await bus.publish(_envelope(tenant_id="beta", connector="github"))
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1.0)

        assert [e.tenant_id for e in scoped] == ["acme"]
        assert [e.tenant_id for e in broad] == ["acme", "beta"]


@pytest.mark.asyncio
class TestRunAll:
    async def test_dedupes_across_tenants(self) -> None:
        bus = InMemoryEventBus()
        consumer = IdempotentConsumer(bus, seen=InMemorySeenStore())
        delivered: list[EventEnvelope] = []

        async def handler(envelope: EventEnvelope) -> None:
            delivered.append(envelope)

        task = asyncio.create_task(consumer.run_all(group="g", handler=handler, max_events=2))
        await asyncio.sleep(0.05)

        await bus.publish(_envelope(idempotency_key="k1", tenant_id="acme"))
        await bus.publish(_envelope(idempotency_key="k1", tenant_id="acme"))
        await bus.publish(_envelope(idempotency_key="k2", tenant_id="beta"))

        count = await asyncio.wait_for(task, timeout=1.0)
        assert count == 2
        assert [e.idempotency_key for e in delivered] == ["k1", "k2"]

    async def test_rejects_a_bus_that_cannot_fan_out(self) -> None:
        class ScopedOnlyBus:
            async def publish(self, envelope: EventEnvelope) -> None: ...

            def subscribe(self, *, group: str, tenant_id: str, connector: str): ...

            async def close(self) -> None: ...

        consumer = IdempotentConsumer(
            ScopedOnlyBus(),  # type: ignore[arg-type]
            seen=InMemorySeenStore(),
        )

        async def handler(envelope: EventEnvelope) -> None: ...

        with pytest.raises(TypeError, match="subscribe_all"):
            await consumer.run_all(group="g", handler=handler)

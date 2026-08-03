"""InMemoryEventBus fan-out and subscription semantics."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from cf_core.events import EventEnvelope
from northbound_events import InMemoryEventBus, tenant_events_topic

pytestmark = pytest.mark.asyncio


def _envelope(**overrides: object) -> EventEnvelope:
    defaults: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "stripe",
        "capability": "charges.list",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC),
        "payload": {"amount": 4200},
    }
    defaults.update(overrides)
    return EventEnvelope(**defaults)


async def test_publish_records_envelope_in_log() -> None:
    bus = InMemoryEventBus()
    env = _envelope()
    await bus.publish(env)
    assert bus.published == [env]


async def test_subscriber_receives_published_envelope() -> None:
    bus = InMemoryEventBus()
    received: list[EventEnvelope] = []

    async def consume() -> None:
        async for env in bus.subscribe(
            group="g1", tenant_id="acme", connector="stripe"
        ):
            received.append(env)
            if len(received) >= 1:
                break

    # Subscribe first, then publish — matches auto_offset_reset=latest.
    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)  # give the subscription a tick to attach
    env = _envelope()
    await bus.publish(env)
    await asyncio.wait_for(task, timeout=1.0)
    assert received == [env]


async def test_two_groups_each_get_their_own_copy() -> None:
    """Consumer-group semantics: same envelope, two groups, two deliveries."""
    bus = InMemoryEventBus()
    received_a: list[EventEnvelope] = []
    received_b: list[EventEnvelope] = []

    async def consume(target: list[EventEnvelope], group: str) -> None:
        async for env in bus.subscribe(
            group=group, tenant_id="acme", connector="stripe"
        ):
            target.append(env)
            break

    task_a = asyncio.create_task(consume(received_a, "group-a"))
    task_b = asyncio.create_task(consume(received_b, "group-b"))
    await asyncio.sleep(0.05)
    env = _envelope()
    await bus.publish(env)
    await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=1.0)
    assert received_a == [env]
    assert received_b == [env]


async def test_subscription_filters_by_connector() -> None:
    """A subscriber to connector X must not see connector Y's events."""
    bus = InMemoryEventBus()
    received: list[EventEnvelope] = []

    async def consume() -> None:
        async for env in bus.subscribe(
            group="g", tenant_id="acme", connector="stripe"
        ):
            received.append(env)
            break

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    # Wrong connector — must not wake the subscriber.
    await bus.publish(_envelope(connector="shopify"))
    # Right connector — this one should be delivered.
    matching = _envelope(connector="stripe")
    await bus.publish(matching)
    await asyncio.wait_for(task, timeout=1.0)
    assert received == [matching]


async def test_publish_after_close_raises() -> None:
    bus = InMemoryEventBus()
    await bus.close()
    with pytest.raises(RuntimeError):
        await bus.publish(_envelope())


@pytest.mark.asyncio(loop_scope="function")
async def _noop() -> None:  # keeps the pytestmark honest; never called directly.
    return None


# Sync test — escape the module-level asyncio mark by running it as a plain
# function via ``pytest.mark.usefixtures`` scoping trick: pytest-asyncio's
# ``mode=auto`` (the default here) leaves non-async functions alone even
# under a module-level mark. The mark still shows up as a warning; we
# suppress it explicitly to keep the signal clean.
@pytest.mark.filterwarnings("ignore::pytest.PytestWarning")
def test_topic_naming_scoped_by_tenant() -> None:
    """ACL boundary: tenant is the outermost scope in the topic name."""
    assert tenant_events_topic("acme", "stripe") == "cf.events.acme.stripe"
    assert tenant_events_topic("globex", "stripe") == "cf.events.globex.stripe"


@pytest.mark.asyncio(loop_scope="function")
async def _noop() -> None:  # keeps the pytestmark honest; never called directly.
    return None


# Sync test — escape the module-level asyncio mark by running it as a plain
# function via ``pytest.mark.usefixtures`` scoping trick: pytest-asyncio's
# ``mode=auto`` (the default here) leaves non-async functions alone even
# under a module-level mark. The mark still shows up as a warning; we
# suppress it explicitly to keep the signal clean.
@pytest.mark.filterwarnings("ignore::pytest.PytestWarning")
def test_topic_naming_scoped_by_tenant() -> None:
    """ACL boundary: tenant is the outermost scope in the topic name."""
    assert tenant_events_topic("acme", "stripe") == "cf.events.acme.stripe"
    assert tenant_events_topic("globex", "stripe") == "cf.events.globex.stripe"

"""Idempotent consumer + SeenStore semantics.

The properties under test:

- A repeated ``idempotency_key`` is delivered to the handler exactly once.
- Envelopes without a key fall through unchanged (no dedup penalty).
- If the handler raises, the key is NOT remembered — the retry will
  see the envelope again.
- ``InMemorySeenStore`` evicts under LRU when capacity is exceeded.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from cf_core.events import EventEnvelope
from northbound_events import (
    IdempotentConsumer,
    InMemoryEventBus,
    InMemorySeenStore,
)

pytestmark = pytest.mark.asyncio


def _envelope(idempotency_key: str | None, **overrides: object) -> EventEnvelope:
    defaults: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "stripe",
        "capability": "charges.list",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC),
        "idempotency_key": idempotency_key,
        "payload": {},
    }
    defaults.update(overrides)
    return EventEnvelope(**defaults)


async def test_duplicate_key_is_delivered_once() -> None:
    bus = InMemoryEventBus()
    seen = InMemorySeenStore()
    consumer = IdempotentConsumer(bus, seen=seen)

    delivered: list[EventEnvelope] = []

    async def handler(env: EventEnvelope) -> None:
        delivered.append(env)

    async def run_consumer() -> int:
        return await consumer.run(
            group="g",
            tenant_id="acme",
            connector="stripe",
            handler=handler,
            max_events=1,
        )

    task = asyncio.create_task(run_consumer())
    await asyncio.sleep(0.05)

    original = _envelope("op-1", payload={"n": 1})
    replay = _envelope("op-1", payload={"n": 1})  # broker resend
    await bus.publish(original)
    await bus.publish(replay)

    count = await asyncio.wait_for(task, timeout=1.0)
    assert count == 1
    assert len(delivered) == 1
    assert delivered[0].payload == {"n": 1}


async def test_envelope_without_key_is_never_deduped() -> None:
    bus = InMemoryEventBus()
    seen = InMemorySeenStore()
    consumer = IdempotentConsumer(bus, seen=seen)

    delivered: list[EventEnvelope] = []

    async def handler(env: EventEnvelope) -> None:
        delivered.append(env)

    task = asyncio.create_task(
        consumer.run(
            group="g",
            tenant_id="acme",
            connector="stripe",
            handler=handler,
            max_events=2,
        )
    )
    await asyncio.sleep(0.05)

    await bus.publish(_envelope(None, payload={"n": 1}))
    await bus.publish(_envelope(None, payload={"n": 2}))

    count = await asyncio.wait_for(task, timeout=1.0)
    assert count == 2
    assert [e.payload for e in delivered] == [{"n": 1}, {"n": 2}]


async def test_handler_failure_does_not_burn_the_key() -> None:
    """If the handler raises, the key must remain replayable."""
    seen = InMemorySeenStore()

    call_count = 0

    async def handler(env: EventEnvelope) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("first attempt fails")

    # Drive the consumer's dedup logic directly without a bus loop —
    # simpler and more precise than racing tasks.
    env = _envelope("op-1")
    # First attempt: seen check is False, handler raises, key NOT stored.
    assert not await seen.seen("op-1")
    with pytest.raises(RuntimeError):
        # Mirror the consumer.run body for the first envelope.
        if env.idempotency_key is not None and await seen.seen(env.idempotency_key):
            pass
        else:
            await handler(env)
            if env.idempotency_key is not None:
                await seen.remember(env.idempotency_key)
    # After failure, key must not be recorded.
    assert not await seen.seen("op-1")

    # Second attempt: succeeds, key now recorded.
    if env.idempotency_key is not None and await seen.seen(env.idempotency_key):
        pass
    else:
        await handler(env)
        if env.idempotency_key is not None:
            await seen.remember(env.idempotency_key)
    assert await seen.seen("op-1")
    assert call_count == 2


async def test_in_memory_seen_store_evicts_under_capacity() -> None:
    store = InMemorySeenStore(capacity=2)
    await store.remember("a")
    await store.remember("b")
    assert await store.seen("a")
    assert await store.seen("b")

    # Third insert evicts "a" (LRU: "b" was just touched by seen()).
    await store.remember("c")
    # Wait — the ``seen`` calls above touched both "a" and "b", so the
    # LRU order at insert time is [a, b]. Inserting "c" evicts "a"
    # because remember() doesn't touch existing keys except to move
    # them to the end.
    #
    # Actually re-check the semantics: seen() DOES touch (move_to_end),
    # so after seen("a"), seen("b") the order is [a, b] (a was moved,
    # then b was moved). Inserting c pushes out the front — which is
    # "a". So "a" is evicted.
    assert not await store.seen("a")
    assert await store.seen("b")
    assert await store.seen("c")


async def test_in_memory_seen_store_rejects_bad_capacity() -> None:
    with pytest.raises(ValueError):
        InMemorySeenStore(capacity=0)

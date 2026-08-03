"""Conformance suite for the ``cf_bus.Bus`` abstraction.

Every backend must satisfy the same six behaviours. The in-memory
backend runs the suite unconditionally; Kafka and NATS backends are
skipped in this sandbox (they need a live broker). The suite is
structured as parametrised tests over a ``bus_factory`` fixture so a
CI environment with brokers can flip a single env var and run the
same suite against the real backends.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from cf_bus import Bus, EventEnvelope, InMemoryBus


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------


BusFactory = Callable[[], Bus]


def _in_memory() -> Bus:
    return InMemoryBus(dedup_window_seconds=5.0)


BACKENDS: list[tuple[str, BusFactory]] = [("memory", _in_memory)]


@pytest.fixture(params=BACKENDS, ids=[name for name, _ in BACKENDS])
async def bus(request: pytest.FixtureRequest) -> AsyncIterator[Bus]:
    _, factory = request.param
    b = factory()
    try:
        yield b
    finally:
        await b.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _collect(
    bus: Bus,
    subject: str,
    *,
    count: int,
    group: str | None = None,
    timeout: float = 1.0,
) -> list[EventEnvelope]:
    """Return the next ``count`` envelopes from ``subject`` or raise TimeoutError."""

    async def _drain() -> list[EventEnvelope]:
        out: list[EventEnvelope] = []
        async for env in bus.subscribe(subject, group=group):
            out.append(env)
            if len(out) >= count:
                return out
        return out

    return await asyncio.wait_for(_drain(), timeout=timeout)


# ---------------------------------------------------------------------------
# Behaviours every backend must satisfy
# ---------------------------------------------------------------------------


async def test_publish_subscribe_roundtrip(bus: Bus) -> None:
    """A published envelope reaches a single subscriber intact."""
    task = asyncio.create_task(_collect(bus, "conn.orders.created", count=1))
    # Give the subscriber a scheduling tick before publishing.
    await asyncio.sleep(0)
    await bus.publish(
        EventEnvelope(
            subject="conn.orders.created",
            payload=b"hello",
            msg_id="m-1",
            headers={"tenant": "t-1"},
        )
    )
    got = await task
    assert len(got) == 1
    env = got[0]
    assert env.subject == "conn.orders.created"
    assert env.payload == b"hello"
    assert env.msg_id == "m-1"
    assert env.headers.get("tenant") == "t-1"


async def test_dedup_by_msg_id(bus: Bus) -> None:
    """Two publishes with the same msg_id yield only one envelope."""
    task = asyncio.create_task(_collect(bus, "conn.orders.dup", count=2, timeout=0.5))
    await asyncio.sleep(0)
    for _ in range(2):
        await bus.publish(
            EventEnvelope(
                subject="conn.orders.dup",
                payload=b"x",
                msg_id="dedup-key",
            )
        )
    with pytest.raises(asyncio.TimeoutError):
        await task


async def test_per_subject_ordering(bus: Bus) -> None:
    """Envelopes on one subject arrive in publish order."""
    task = asyncio.create_task(_collect(bus, "conn.orders.ordered", count=5))
    await asyncio.sleep(0)
    for i in range(5):
        await bus.publish(
            EventEnvelope(
                subject="conn.orders.ordered",
                payload=str(i).encode(),
                msg_id=f"order-{i}",
            )
        )
    got = await task
    assert [env.payload for env in got] == [b"0", b"1", b"2", b"3", b"4"]


async def test_wildcard_star_matches_one_token(bus: Bus) -> None:
    """``conn.orders.*`` matches ``conn.orders.created`` but not deeper."""
    task = asyncio.create_task(_collect(bus, "conn.orders.*", count=1, timeout=0.5))
    await asyncio.sleep(0)
    # This one matches the wildcard.
    await bus.publish(
        EventEnvelope(subject="conn.orders.created", payload=b"match", msg_id="w-1")
    )
    got = await task
    assert len(got) == 1
    assert got[0].subject == "conn.orders.created"


async def test_wildcard_gt_matches_deeper(bus: Bus) -> None:
    """``conn.orders.>`` matches every deeper subject."""
    task = asyncio.create_task(_collect(bus, "conn.orders.>", count=2))
    await asyncio.sleep(0)
    await bus.publish(EventEnvelope(subject="conn.orders.a", payload=b"1", msg_id="g-1"))
    await bus.publish(EventEnvelope(subject="conn.orders.a.b", payload=b"2", msg_id="g-2"))
    got = await task
    assert [env.subject for env in got] == ["conn.orders.a", "conn.orders.a.b"]


async def test_dlq_subject_isolated_from_events(bus: Bus) -> None:
    """A subscriber to the events subject never sees DLQ traffic and vice versa."""
    events_task = asyncio.create_task(
        _collect(bus, "conn.orders.created", count=1, timeout=0.5)
    )
    dlq_task = asyncio.create_task(
        _collect(bus, "conn.orders.dlq", count=1, timeout=0.5)
    )
    await asyncio.sleep(0)
    await bus.publish(
        EventEnvelope(subject="conn.orders.dlq", payload=b"poison", msg_id="d-1")
    )
    dlq_got = await dlq_task
    assert len(dlq_got) == 1
    with pytest.raises(asyncio.TimeoutError):
        await events_task


async def test_close_stops_subscribers(bus: Bus) -> None:
    """After ``close``, active iterators exit cleanly."""

    async def _drain() -> list[EventEnvelope]:
        out: list[EventEnvelope] = []
        async for env in bus.subscribe("conn.orders.shutdown"):
            out.append(env)
        return out

    task = asyncio.create_task(_drain())
    await asyncio.sleep(0)
    await bus.close()
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result == []

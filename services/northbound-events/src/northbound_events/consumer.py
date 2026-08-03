"""Idempotent consumer sample.

At-least-once delivery means every consumer must be prepared for the
same envelope to arrive twice — a broker resend after a network flake,
a rebalance replaying uncommitted offsets, or a producer retry that
duplicated a record before ``enable_idempotence`` was on.

``IdempotentConsumer`` collapses those replays by remembering the
``idempotency_key`` of every envelope it has already delivered. The
memory lives in a :class:`SeenStore`, which is a small Protocol so
production can back it with Redis or a database; the bundled
:class:`InMemorySeenStore` is a bounded LRU that's fine for tests and
single-process demos.

Envelopes without an ``idempotency_key`` fall through unchanged —
capabilities that don't need dedup (e.g. heartbeat streams) don't
pay the cost.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Protocol, runtime_checkable

from cf_core.events import EventEnvelope

from northbound_events.bus import EventBus, FanoutEventBus


@runtime_checkable
class SeenStore(Protocol):
    """Dedupe table keyed by idempotency key."""

    async def seen(self, key: str) -> bool:  # pragma: no cover - protocol
        """Return True if ``key`` has been observed."""
        ...

    async def remember(self, key: str) -> None:  # pragma: no cover - protocol
        """Record ``key`` as observed. Must be safe to call twice."""
        ...


class InMemorySeenStore:
    """Bounded LRU seen-store.

    Once the store fills, the oldest key is evicted. That means a
    duplicate arriving *after* the eviction will be delivered again —
    consumers that need cross-restart dedup should back this with a
    persistent store instead.
    """

    __slots__ = ("_capacity", "_keys")

    def __init__(self, *, capacity: int = 100_000) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        # ``OrderedDict`` gives O(1) LRU under ``move_to_end``.
        self._keys: OrderedDict[str, None] = OrderedDict()

    async def seen(self, key: str) -> bool:
        if key in self._keys:
            # Touch to mark recently-used so we don't evict a hot key.
            self._keys.move_to_end(key)
            return True
        return False

    async def remember(self, key: str) -> None:
        if key in self._keys:
            self._keys.move_to_end(key)
            return
        self._keys[key] = None
        if len(self._keys) > self._capacity:
            # popitem(last=False) drops the oldest entry.
            self._keys.popitem(last=False)

    def __len__(self) -> int:  # pragma: no cover - debug aid
        return len(self._keys)


# ---------------------------------------------------------------------------
# Consumer
# ---------------------------------------------------------------------------


class IdempotentConsumer:
    """Wraps an :class:`EventBus` subscription with dedup.

    Usage::

        consumer = IdempotentConsumer(bus, seen=InMemorySeenStore())
        await consumer.run(
            group="my-app",
            tenant_id="acme",
            connector="stripe",
            handler=my_handler,
        )

    ``handler`` is invoked once per *distinct* envelope. If it raises,
    the key is NOT remembered — so the next replay will retry the
    handler. That's the right default: dedup should only fire for
    successfully processed records.
    """

    __slots__ = ("_bus", "_seen")

    def __init__(self, bus: EventBus, *, seen: SeenStore) -> None:
        self._bus = bus
        self._seen = seen

    async def run(
        self,
        *,
        group: str,
        tenant_id: str,
        connector: str,
        handler: Callable[[EventEnvelope], Awaitable[None]],
        max_events: int | None = None,
    ) -> int:
        """Consume envelopes until ``max_events`` or the bus closes.

        Returns the number of envelopes actually delivered to
        ``handler`` (i.e. after dedup). ``max_events`` is primarily a
        test aid so a subscription can terminate deterministically.
        """
        stream: AsyncIterator[EventEnvelope] = self._bus.subscribe(
            group=group, tenant_id=tenant_id, connector=connector
        )
        return await self._pump(stream, handler=handler, max_events=max_events)

    async def run_all(
        self,
        *,
        group: str,
        handler: Callable[[EventEnvelope], Awaitable[None]],
        max_events: int | None = None,
    ) -> int:
        """Same as :meth:`run`, but across every tenant and connector.

        Requires a bus implementing :class:`FanoutEventBus`. Platform
        components that fan out on a tenant's behalf — the webhook
        delivery plane — use this so onboarding a tenant doesn't need a
        consumer restart.
        """
        if not isinstance(self._bus, FanoutEventBus):
            raise TypeError(
                f"{type(self._bus).__name__} does not support cross-tenant "
                "subscription; it must implement subscribe_all()"
            )
        stream: AsyncIterator[EventEnvelope] = self._bus.subscribe_all(group=group)
        return await self._pump(stream, handler=handler, max_events=max_events)

    async def _pump(
        self,
        stream: AsyncIterator[EventEnvelope],
        *,
        handler: Callable[[EventEnvelope], Awaitable[None]],
        max_events: int | None,
    ) -> int:
        delivered = 0
        async for envelope in stream:
            key = envelope.idempotency_key
            if key is not None and await self._seen.seen(key):
                # Duplicate — swallow silently. Consumers that want to
                # observe dedup should read metrics, not log noise.
                continue
            await handler(envelope)
            if key is not None:
                await self._seen.remember(key)
            delivered += 1
            if max_events is not None and delivered >= max_events:
                break
        return delivered


__all__ = [
    "IdempotentConsumer",
    "InMemorySeenStore",
    "SeenStore",
]

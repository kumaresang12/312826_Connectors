"""In-memory subscription and dead-letter storage.

Both are Protocol-typed so a Redis/DB implementation can drop in
later; the in-memory versions are sufficient for tests and
single-process demos. Locking is fine-grained (an ``asyncio.Lock``
around the dict) because the FastAPI admin routes and the delivery
worker share the store from the same event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from northbound_webhooks.models import DeliveryRecord, Subscription


@runtime_checkable
class SubscriptionStore(Protocol):
    """CRUD contract for subscriptions."""

    async def add(self, subscription: Subscription) -> None:  # pragma: no cover
        ...

    async def get(self, subscription_id: str) -> Subscription | None:  # pragma: no cover
        ...

    async def delete(self, subscription_id: str) -> bool:  # pragma: no cover
        ...

    async def list_all(self) -> list[Subscription]:  # pragma: no cover
        ...

    async def matching(
        self, *, tenant_id: str, connector: str, capability: str
    ) -> list[Subscription]:  # pragma: no cover
        ...


class InMemorySubscriptionStore:
    """Dict-backed store with an ``asyncio.Lock`` for concurrency."""

    __slots__ = ("_lock", "_subs")

    def __init__(self) -> None:
        self._subs: dict[str, Subscription] = {}
        self._lock = asyncio.Lock()

    async def add(self, subscription: Subscription) -> None:
        async with self._lock:
            if subscription.id in self._subs:
                # The admin route builds a fresh id on POST, so a
                # collision here means a duplicate insert — surface it
                # rather than silently overwrite.
                raise ValueError(f"subscription {subscription.id!r} already exists")
            self._subs[subscription.id] = subscription

    async def get(self, subscription_id: str) -> Subscription | None:
        async with self._lock:
            return self._subs.get(subscription_id)

    async def delete(self, subscription_id: str) -> bool:
        async with self._lock:
            return self._subs.pop(subscription_id, None) is not None

    async def list_all(self) -> list[Subscription]:
        async with self._lock:
            return list(self._subs.values())

    async def matching(
        self, *, tenant_id: str, connector: str, capability: str
    ) -> list[Subscription]:
        async with self._lock:
            # Snapshot under the lock, filter outside — filter is
            # pure and the snapshot is cheap.
            snapshot: Iterable[Subscription] = list(self._subs.values())
        return [
            s
            for s in snapshot
            if s.matches(tenant_id=tenant_id, connector=connector, capability=capability)
        ]


@runtime_checkable
class DeadLetterSink(Protocol):
    """Where deliveries go after they exhaust their retry budget."""

    async def push(self, record: DeliveryRecord) -> None:  # pragma: no cover
        ...

    async def list_all(self) -> list[DeliveryRecord]:  # pragma: no cover
        ...


class InMemoryDeadLetterSink:
    """Bounded FIFO of dead-lettered deliveries.

    ``capacity`` caps memory: once full, the oldest record is dropped.
    Production should route to a Kafka DLQ topic + persistent store;
    this class is just enough for tests and a ``GET /dead-letter``
    admin view.
    """

    __slots__ = ("_capacity", "_lock", "_records")

    def __init__(self, *, capacity: int = 10_000) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._records: list[DeliveryRecord] = []
        self._lock = asyncio.Lock()

    async def push(self, record: DeliveryRecord) -> None:
        async with self._lock:
            self._records.append(record)
            if len(self._records) > self._capacity:
                # Drop-oldest: matches the semantics operators expect
                # of an in-memory DLQ (bounded, not lossy for the
                # freshest problems).
                del self._records[0 : len(self._records) - self._capacity]

    async def list_all(self) -> list[DeliveryRecord]:
        async with self._lock:
            return list(self._records)


__all__ = [
    "DeadLetterSink",
    "InMemoryDeadLetterSink",
    "InMemorySubscriptionStore",
    "SubscriptionStore",
]

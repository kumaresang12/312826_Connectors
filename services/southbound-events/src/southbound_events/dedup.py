"""Dedup keys and the in-process seen-store.

Why this exists
---------------

Every hop in the inbound path is at-least-once. A ServiceNow Business
Rule re-fires when a transaction is retried, EventBridge retries a
failed target, and SQS redelivers anything whose visibility timeout
lapses before deletion. Without a dedup gate, one incident update can
reach the platform three times and be actioned three times.

The key
-------

:func:`dedup_key` pairs the record with its update stamp rather than
using ``sys_id`` alone or a per-delivery id. ``sys_id`` alone would
collapse every later update of an incident into the first one; a
per-delivery id would never collide, which defeats the point, because a
re-driven Business Rule mints a fresh one for the same change.

The store
---------

:class:`SeenStore` is structurally identical to the protocol
``northbound_events.consumer`` already defines, so the two planes share
one dedup vocabulary without this service depending on the outbound one.
:class:`InMemorySeenStore` is a bounded LRU — fine for tests, wrong for
production, because a restart forgets everything and an eviction lets an
old duplicate through. Use ``southbound_events.db.store.SqlSeenStore``
for anything real.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Protocol, runtime_checkable

from southbound_events.models import unwrap_detail


@runtime_checkable
class SeenStore(Protocol):
    """Dedupe table keyed by an opaque string."""

    async def seen(self, key: str) -> bool:  # pragma: no cover - protocol
        """Return True if ``key`` has been observed."""
        ...

    async def remember(self, key: str) -> None:  # pragma: no cover - protocol
        """Record ``key`` as observed. Must be safe to call twice."""
        ...


def dedup_key(tenant: str, event: dict[str, Any]) -> str:
    """Build the dedup key for one version of one source record.

    Tenant-scoped, because two tenants' ServiceNow instances can and do
    issue the same ``sys_id``; without the prefix one tenant's event
    could suppress another's.
    """
    payload = unwrap_detail(event)
    table = ""
    for field in ("table", "sys_class_name"):
        value = payload.get(field)
        if isinstance(value, str) and value:
            table = value
            break
    return ":".join(
        (
            tenant,
            table or "unknown",
            str(payload.get("sys_id", "")),
            str(payload.get("sys_updated_on", "")),
        )
    )


class InMemorySeenStore:
    """Bounded LRU seen-store. Loses its memory on restart."""

    __slots__ = ("_capacity", "_keys")

    def __init__(self, *, capacity: int = 100_000) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._keys: OrderedDict[str, None] = OrderedDict()

    async def seen(self, key: str) -> bool:
        if key in self._keys:
            self._keys.move_to_end(key)
            return True
        return False

    async def remember(self, key: str) -> None:
        if key in self._keys:
            self._keys.move_to_end(key)
            return
        self._keys[key] = None
        if len(self._keys) > self._capacity:
            self._keys.popitem(last=False)

    def __len__(self) -> int:  # pragma: no cover - debug aid
        return len(self._keys)


__all__ = ["InMemorySeenStore", "SeenStore", "dedup_key"]

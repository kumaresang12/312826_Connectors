"""Deterministic in-memory ``Bus`` backend used in tests and local dev.

Semantics implemented:

- **At-least-once delivery within a group.** Subscribers with the same
  ``group`` share a round-robin queue; subscribers with different groups
  each receive every envelope.
- **Deduplication.** An envelope whose ``msg_id`` was already seen inside
  ``dedup_window`` (default 120 s, matching JetStream's config in the
  requirements doc) is dropped on ``publish``.
- **Per-subject ordering.** Within one subject, envelopes are yielded
  in publish order.
- **Wildcards.** ``subscribe("conn.orders.*")`` and
  ``subscribe("conn.orders.>")`` work under the same rules the JetStream
  backend uses (see ``_matching.subject_matches``).

The fake is intentionally faithful — every property tested by the
conformance suite is a property real backends must also satisfy.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from cf_bus._matching import subject_matches
from cf_bus.envelope import EventEnvelope


class _Subscription:
    """One live subscriber."""

    __slots__ = ("group", "pattern", "queue")

    def __init__(self, *, pattern: str, group: str | None) -> None:
        self.pattern = pattern
        self.group = group
        self.queue: asyncio.Queue[EventEnvelope | None] = asyncio.Queue()


class InMemoryBus:
    """Deterministic fake; every operation is O(subscribers)."""

    def __init__(self, *, dedup_window_seconds: float = 120.0) -> None:
        self._subs: list[_Subscription] = []
        # Group-shared cursor so competing consumers round-robin fairly.
        self._group_cursor: dict[tuple[str, str], int] = defaultdict(int)
        self._closed = False
        self._dedup: deque[tuple[str, datetime]] = deque()
        self._dedup_seen: set[str] = set()
        self._dedup_window = timedelta(seconds=dedup_window_seconds)

    # ------------------------------------------------------------------
    # Bus protocol
    # ------------------------------------------------------------------

    async def publish(self, envelope: EventEnvelope) -> None:
        if self._closed:
            raise RuntimeError("InMemoryBus is closed")
        if envelope.msg_id is not None and self._is_duplicate(envelope.msg_id):
            return
        stamped = envelope if envelope.timestamp else envelope.with_timestamp()
        matching = [s for s in self._subs if subject_matches(s.pattern, stamped.subject)]

        # Split by group: same-group subscribers round-robin, different
        # groups each get their own copy. ``group=None`` counts as its
        # own group per subscriber (broadcast).
        by_group: dict[str | None, list[_Subscription]] = defaultdict(list)
        for sub in matching:
            by_group[sub.group].append(sub)

        for group, members in by_group.items():
            if group is None:
                # Broadcast: every group=None subscriber gets a copy.
                for sub in members:
                    await sub.queue.put(stamped)
                continue
            key = (group, stamped.subject)
            cursor = self._group_cursor[key] % len(members)
            self._group_cursor[key] = cursor + 1
            await members[cursor].queue.put(stamped)

    def subscribe(
        self,
        subject: str,
        *,
        group: str | None = None,
    ) -> AsyncIterator[EventEnvelope]:
        sub = _Subscription(pattern=subject, group=group)
        self._subs.append(sub)
        return self._iterate(sub)

    async def close(self) -> None:
        self._closed = True
        # Wake every live iterator so ``async for`` exits cleanly.
        for sub in self._subs:
            await sub.queue.put(None)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _iterate(self, sub: _Subscription) -> AsyncIterator[EventEnvelope]:
        try:
            while True:
                item = await sub.queue.get()
                if item is None:
                    return
                yield item
        finally:
            # Best-effort unlink so a cancelled iterator stops receiving.
            if sub in self._subs:
                self._subs.remove(sub)

    def _is_duplicate(self, msg_id: str) -> bool:
        now = datetime.now(UTC)
        # Evict expired entries.
        while self._dedup and (now - self._dedup[0][1]) > self._dedup_window:
            expired_id, _ = self._dedup.popleft()
            self._dedup_seen.discard(expired_id)
        if msg_id in self._dedup_seen:
            return True
        self._dedup_seen.add(msg_id)
        self._dedup.append((msg_id, now))
        return False


__all__ = ["InMemoryBus"]

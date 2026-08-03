"""The ``Bus`` protocol every backend implements.

A backend has three responsibilities:

1. ``publish(envelope)``     — best-effort at-least-once delivery.
   Idempotence is caller-driven via ``EventEnvelope.msg_id``.
2. ``subscribe(subject, *, group=None)`` — return an async iterator
   over envelopes matching ``subject``. ``subject`` is either an exact
   name or a backend-native wildcard (``cf.runs.*`` on Kafka via
   regex-subscribe, ``conn.foo.>`` on JetStream). Both backends
   translate the same simple ``*`` wildcard on the last segment;
   anything richer is passed through unchanged.
3. ``close()``               — release network resources.

The protocol is intentionally small so the InMemory fake is a faithful
substitute in tests; the conformance suite verifies this.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from cf_bus.envelope import EventEnvelope


@runtime_checkable
class Bus(Protocol):
    """Bidirectional pub/sub with deduplication semantics."""

    async def publish(self, envelope: EventEnvelope) -> None:
        """Publish one envelope to its declared subject.

        Duplicates (same ``msg_id`` within the backend's dedup window)
        are silently absorbed. Envelopes without a ``msg_id`` are always
        delivered; the caller opted out of dedup.
        """
        ...

    def subscribe(
        self,
        subject: str,
        *,
        group: str | None = None,
    ) -> AsyncIterator[EventEnvelope]:
        """Return an async iterator over envelopes for ``subject``.

        ``group`` gives competing-consumer semantics: two subscribers
        with the same group see disjoint envelopes; different groups
        each see every envelope.
        """
        ...

    async def close(self) -> None:
        """Release backend resources. Idempotent."""
        ...


__all__ = ["Bus"]

"""The intake loop: queue -> dedup -> EventEnvelope -> sink.

This is the whole service. Everything else is a port: where messages come
from (:mod:`southbound_events.source`), where dedup state lives
(:mod:`southbound_events.dedup`), and what happens to the envelope
(``sink``).

Ordering of the three side effects
----------------------------------

Deliver, then remember, then ack — in that order, and the order is the
design.

- **Remembering before delivering** would drop an event whose delivery
  then failed: the retry would arrive, be recognised as a duplicate, and
  be silently discarded. Silent loss is the worst failure mode an event
  pipeline has.
- **Acking before delivering** has the same effect one layer down: the
  queue forgets the message and nothing brings it back.

So a crash between deliver and ack causes a *duplicate*, which the
seen-store then absorbs, and a crash before delivery causes a
*redelivery*, which is what the queue is for. Both are recoverable; loss
is not. That asymmetry is why this service is at-least-once with dedup
rather than at-most-once.

A failed message is left unacked and the batch keeps going, so one bad
event cannot block the ones behind it — after the queue's redrive policy
gives up, it lands in the DLQ where it can be inspected.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cf_core.events import EventEnvelope

from southbound_events.dedup import SeenStore, dedup_key
from southbound_events.models import InboundMessage, unwrap_detail
from southbound_events.source import EventSource

logger = logging.getLogger(__name__)

#: The connector and capability inbound ServiceNow events are attributed
#: to. Matches the capability added to the servicenow connector package.
DEFAULT_CONNECTOR = "servicenow"
DEFAULT_CAPABILITY = "ingest_events"

#: ServiceNow serialises datetimes as UTC ``YYYY-MM-DD HH:MM:SS``.
_SNOW_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"

EventSink = Callable[[EventEnvelope], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class IntakeResult:
    """What one drain of the queue did."""

    received: int = 0
    delivered: int = 0
    duplicates: int = 0
    failed: int = 0
    skipped: int = 0

    def __add__(self, other: IntakeResult) -> IntakeResult:
        return IntakeResult(
            received=self.received + other.received,
            delivered=self.delivered + other.delivered,
            duplicates=self.duplicates + other.duplicates,
            failed=self.failed + other.failed,
            skipped=self.skipped + other.skipped,
        )


def occurred_at_of(event: dict[str, Any]) -> datetime:
    """Best-effort source timestamp for an inbound event.

    Falls back to now() when the instance sends something unparseable —
    an envelope with a slightly wrong timestamp is worth more than a
    rejected event, and the original string survives in the payload.
    """
    raw = event.get("sys_updated_on")
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.strptime(raw.strip(), _SNOW_DATETIME_FORMAT).replace(
                tzinfo=UTC
            )
        except ValueError:
            try:
                parsed = datetime.fromisoformat(raw.strip())
            except ValueError:
                return datetime.now(UTC)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)


class EventIntake:
    """Drains inbound events for one tenant connection."""

    __slots__ = (
        "_capability",
        "_connection_id",
        "_connector",
        "_seen",
        "_sink",
        "_source",
        "_tenant",
    )

    def __init__(
        self,
        *,
        source: EventSource,
        seen: SeenStore,
        sink: EventSink,
        tenant: str,
        connection_id: str,
        connector: str = DEFAULT_CONNECTOR,
        capability: str = DEFAULT_CAPABILITY,
    ) -> None:
        self._source = source
        self._seen = seen
        self._sink = sink
        self._tenant = tenant
        self._connection_id = connection_id
        self._connector = connector
        self._capability = capability

    def to_envelope(self, message: InboundMessage) -> EventEnvelope:
        """Wrap one inbound message as a tenant-facing envelope."""
        event = unwrap_detail(message.body)
        return EventEnvelope(
            tenant_id=self._tenant,
            connection_id=self._connection_id,
            connector=self._connector,
            capability=self._capability,
            occurred_at=occurred_at_of(event),
            payload=event,
            idempotency_key=dedup_key(self._tenant, event),
        )

    async def ingest_one(self, message: InboundMessage, *, ack: bool = True) -> str:
        """Process one message. Returns the outcome for the tally.

        ``ack=False`` is for an event injected by hand rather than pulled
        from the queue: there is no receipt handle to settle, but the
        dedup and delivery path must be identical, or a manual replay
        would not behave like the thing it is replaying.
        """
        event = unwrap_detail(message.body)
        if not event:
            # Nothing to key on and nothing to deliver. Acked rather than
            # left to redeliver forever; the queue is not a bug tracker.
            if ack:
                await self._source.ack(message)
            return "skipped"

        key = dedup_key(self._tenant, event)
        if await self._seen.seen(key):
            if ack:
                await self._source.ack(message)
            return "duplicate"

        await self._sink(self.to_envelope(message))
        await self._seen.remember(key)
        if ack:
            await self._source.ack(message)
        return "delivered"

    async def run_once(self, *, max_messages: int = 10) -> IntakeResult:
        """Poll once and process whatever came back."""
        messages = await self._source.poll(max_messages=max_messages)
        if not messages:
            return IntakeResult()

        delivered = duplicates = failed = skipped = 0
        for message in messages:
            try:
                outcome = await self.ingest_one(message)
            except Exception:
                # Deliberately broad: a handler failure must not take the
                # loop down, and the message stays unacked so the queue
                # redelivers it.
                logger.exception(
                    "inbound event failed", extra={"message_id": message.message_id}
                )
                failed += 1
                continue
            if outcome == "delivered":
                delivered += 1
            elif outcome == "duplicate":
                duplicates += 1
            else:
                skipped += 1

        return IntakeResult(
            received=len(messages),
            delivered=delivered,
            duplicates=duplicates,
            failed=failed,
            skipped=skipped,
        )

    async def run(self, *, max_batches: int, max_messages: int = 10) -> IntakeResult:
        """Drain up to ``max_batches`` batches, stopping when idle.

        Bounded rather than infinite so the caller owns the lifecycle —
        the container runs this under a supervisor loop, and tests run it
        for a known number of batches without needing a cancellation
        dance.
        """
        total = IntakeResult()
        for _ in range(max_batches):
            result = await self.run_once(max_messages=max_messages)
            if result.received == 0:
                break
            total = total + result
        return total


__all__ = [
    "DEFAULT_CAPABILITY",
    "DEFAULT_CONNECTOR",
    "EventIntake",
    "EventSink",
    "IntakeResult",
    "occurred_at_of",
]

"""Event bus abstractions for the async northbound plane.

``EventBus`` is a small Protocol with two operations:

- ``publish(envelope)`` — durable-ish send. In-memory implementations
  route synchronously; Kafka blocks on ``send_and_wait`` with
  ``acks=all`` so the caller only sees success after the broker has
  the record.
- ``subscribe(group)`` — an async iterator of envelopes for the given
  consumer group. Used by :mod:`northbound_events.consumer`.
- ``subscribe_all(group)`` — the same, but across *every* tenant and
  connector. A per-tenant subscription is the right shape for a tenant
  consuming its own events; platform-side fan-out (the webhook plane)
  needs to see the whole stream without being told the tenant list up
  front, which is what this is for.

Two implementations ship in-tree:

- :class:`InMemoryEventBus` — deterministic, single-process, no Kafka
  dependency. This is what the FastAPI app uses when
  ``CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS`` is unset, and what tests use.
- :class:`AiokafkaEventBus` — production. Partitions on
  ``envelope.partition_key`` (i.e. ``tenant:connection``) so all events
  for one connection land on one partition, preserving per-connection
  order — the only ordering guarantee we make.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from cf_core.events import EventEnvelope

if TYPE_CHECKING:  # pragma: no cover - types only
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

log = logging.getLogger(__name__)


TOPIC_EVENTS_PREFIX = "cf.events."

#: Matches every topic :func:`tenant_events_topic` can produce. Used for
#: the cross-tenant fan-out subscription, where the set of tenants isn't
#: known at subscribe time and new tenants must be picked up without a
#: consumer restart.
EVENTS_TOPIC_PATTERN = r"^cf\.events\..+"

#: How often a pattern-subscribed consumer refreshes cluster metadata.
#: aiokafka defaults to 5 minutes, which would leave a brand-new tenant's
#: events undelivered for that long. 30s trades a little broker chatter
#: for a bounded discovery lag.
_PATTERN_METADATA_MAX_AGE_MS = 30_000

#: Maximum Kafka message size (bytes) this bus produces and consumes.
#:
#: Kept in lockstep with ``runtime_worker.kafka.MAX_MESSAGE_BYTES`` and the
#: broker's ``message.max.bytes`` / ``replica.fetch.max.bytes`` (both 10 MiB in
#: deploy/local/docker-compose.yaml). Alignment is not cosmetic here: the
#: results bridge *republishes* a runtime ``RunResult`` onto ``cf.events.*``, so
#: at aiokafka's 1 MiB default this bus happily consumes a payload the runtime
#: was configured to allow and then cannot forward it. The failed publish never
#: commits the offset, so the record is redelivered forever and the consumer
#: group wedges in a rebalance loop — the failure mode the runtime constant's
#: comment warns about, one hop downstream. An ``aws-s3.sync_objects`` result
#: with ``include_body`` hydrated clears 1 MiB from a handful of documents.
MAX_MESSAGE_BYTES = 10 * 1024 * 1024


def tenant_events_topic(tenant_id: str, connector: str) -> str:
    """Tenant-facing topic for a connector's events.

    Splitting by ``tenant_id`` at the topic level makes ACL-scoping a
    trivial broker-side concern: a tenant subscription only needs read
    on ``cf.events.{tenant_id}.*``.
    """
    return f"{TOPIC_EVENTS_PREFIX}{tenant_id}.{connector}"


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class EventBus(Protocol):
    """Minimal publish/subscribe contract for envelopes."""

    async def publish(self, envelope: EventEnvelope) -> None:  # pragma: no cover
        ...

    def subscribe(
        self, *, group: str, tenant_id: str, connector: str
    ) -> AsyncIterator[EventEnvelope]:  # pragma: no cover
        ...

    async def close(self) -> None:  # pragma: no cover
        ...


@runtime_checkable
class FanoutEventBus(EventBus, Protocol):
    """An :class:`EventBus` that can also stream every tenant's events.

    Split from :class:`EventBus` rather than folded into it so existing
    test doubles that only implement publish/subscribe keep satisfying
    the base Protocol.
    """

    def subscribe_all(
        self, *, group: str
    ) -> AsyncIterator[EventEnvelope]:  # pragma: no cover
        ...


# ---------------------------------------------------------------------------
# In-memory implementation
# ---------------------------------------------------------------------------


class InMemoryEventBus:
    """Deterministic single-process bus for tests and dev.

    Envelopes published for a given ``(tenant_id, connector)`` land on
    a dedicated queue per consumer group. That mirrors Kafka's
    consumer-group semantics closely enough that the same consumer
    code works against both without change.
    """

    __slots__ = ("_closed", "_fanout", "_groups", "_lock", "_published")

    def __init__(self) -> None:
        # Keyed by (group, tenant_id, connector) → asyncio.Queue.
        self._groups: dict[tuple[str, str, str], asyncio.Queue[EventEnvelope]] = {}
        # Keyed by group → asyncio.Queue. Receives every envelope
        # regardless of tenant/connector.
        self._fanout: dict[str, asyncio.Queue[EventEnvelope]] = {}
        # Ordered log of everything ever published — handy for tests
        # that want to assert fan-out without draining the queue.
        self._published: list[EventEnvelope] = []
        self._lock = asyncio.Lock()
        self._closed = False

    async def publish(self, envelope: EventEnvelope) -> None:
        if self._closed:
            raise RuntimeError("bus is closed")
        async with self._lock:
            self._published.append(envelope)
            # Fan-out to every group already subscribed to this
            # (tenant, connector). Groups that subscribe *after* the
            # publish don't see it — same as Kafka with
            # ``auto_offset_reset=latest``.
            for (group, tenant, connector), queue in self._groups.items():
                if tenant == envelope.tenant_id and connector == envelope.connector:
                    queue.put_nowait(envelope)
            for queue in self._fanout.values():
                queue.put_nowait(envelope)

    async def subscribe(
        self, *, group: str, tenant_id: str, connector: str
    ) -> AsyncIterator[EventEnvelope]:
        key = (group, tenant_id, connector)
        queue = self._groups.setdefault(key, asyncio.Queue())
        async for envelope in self._drain(queue):
            yield envelope

    async def subscribe_all(self, *, group: str) -> AsyncIterator[EventEnvelope]:
        queue = self._fanout.setdefault(group, asyncio.Queue())
        async for envelope in self._drain(queue):
            yield envelope

    async def _drain(
        self, queue: asyncio.Queue[EventEnvelope]
    ) -> AsyncIterator[EventEnvelope]:
        while not self._closed:
            try:
                # Poll rather than block forever so ``close()`` wakes us.
                envelope = await asyncio.wait_for(queue.get(), timeout=0.1)
            except TimeoutError:
                continue
            yield envelope

    async def close(self) -> None:
        self._closed = True

    # ---- Test helpers ----

    @property
    def published(self) -> list[EventEnvelope]:
        """All envelopes ever published, in publish order. Read-only."""
        return list(self._published)


# ---------------------------------------------------------------------------
# Aiokafka implementation (optional)
# ---------------------------------------------------------------------------


def _require_aiokafka() -> None:
    try:
        import aiokafka  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise RuntimeError(
            "aiokafka is not installed — install the `[kafka]` extra "
            "(`uv pip install 'northbound-events[kafka]'`) to use "
            "AiokafkaEventBus."
        ) from exc


def encode_envelope(envelope: EventEnvelope) -> bytes:
    """Serialise an envelope to bytes for the Kafka wire."""
    return json.dumps(envelope.model_dump(mode="json")).encode("utf-8")


def decode_envelope(payload: bytes) -> EventEnvelope:
    """Deserialise a Kafka message body into an ``EventEnvelope``."""
    return EventEnvelope.model_validate(json.loads(payload.decode("utf-8")))


class AiokafkaEventBus:
    """Production bus backed by aiokafka.

    - Producer uses ``enable_idempotence=True`` + ``acks="all"`` so a
      broker-side resend doesn't create duplicate records under a
      network flake. Consumers still see one delivery per record.
    - Partition key is ``envelope.partition_key`` so per-connection
      order is preserved across a re-balance.
    - Consumer offsets are committed manually after the caller consumes
      each record — at-least-once, matching the runtime worker.
    """

    __slots__ = ("_bootstrap", "_consumers", "_producer")

    def __init__(self, *, bootstrap_servers: str) -> None:
        _require_aiokafka()
        self._bootstrap = bootstrap_servers
        self._producer: AIOKafkaProducer | None = None
        self._consumers: list[AIOKafkaConsumer] = []

    async def _ensure_producer(self) -> AIOKafkaProducer:
        if self._producer is not None:
            return self._producer
        from aiokafka import AIOKafkaProducer

        producer = AIOKafkaProducer(
            bootstrap_servers=self._bootstrap,
            enable_idempotence=True,
            acks="all",
            # See MAX_MESSAGE_BYTES: this bus republishes runtime results, so
            # anything the runtime could legitimately emit must fit here too.
            max_request_size=MAX_MESSAGE_BYTES,
        )
        await producer.start()
        self._producer = producer
        return producer

    async def publish(self, envelope: EventEnvelope) -> None:
        producer = await self._ensure_producer()
        topic = tenant_events_topic(envelope.tenant_id, envelope.connector)
        await producer.send_and_wait(
            topic,
            value=encode_envelope(envelope),
            key=envelope.partition_key.encode("utf-8"),
        )

    def _new_consumer(
        self, *topics: str, group: str, **kwargs: object
    ) -> AIOKafkaConsumer:
        """Build a consumer with the settings every subscription shares.

        Manual commit + earliest offsets give at-least-once delivery;
        the caller decides which topics (or pattern) to attach.
        """
        from aiokafka import AIOKafkaConsumer

        return AIOKafkaConsumer(
            *topics,
            bootstrap_servers=self._bootstrap,
            group_id=group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            # Match the producer ceiling so a record this bus can publish is
            # also fetchable, instead of stalling its partition.
            max_partition_fetch_bytes=MAX_MESSAGE_BYTES,
            fetch_max_bytes=MAX_MESSAGE_BYTES,
            **kwargs,
        )

    async def subscribe(
        self, *, group: str, tenant_id: str, connector: str
    ) -> AsyncIterator[EventEnvelope]:
        consumer = self._new_consumer(
            tenant_events_topic(tenant_id, connector), group=group
        )
        async for envelope in self._consume(consumer):
            yield envelope

    async def subscribe_all(self, *, group: str) -> AsyncIterator[EventEnvelope]:
        consumer = self._new_consumer(
            group=group, metadata_max_age_ms=_PATTERN_METADATA_MAX_AGE_MS
        )
        # Pattern subscription must be set before ``start()``; topics
        # created later are picked up on the next metadata refresh.
        consumer.subscribe(pattern=EVENTS_TOPIC_PATTERN)
        async for envelope in self._consume(consumer):
            yield envelope

    async def _consume(
        self, consumer: AIOKafkaConsumer
    ) -> AsyncIterator[EventEnvelope]:
        """Start ``consumer``, yield decoded envelopes, commit after each.

        Commit happens *after* the caller's ``async for`` body returns,
        so a handler that raises leaves the offset uncommitted and the
        record is redelivered — at-least-once, matching the runtime
        worker. A record we can't decode is committed and skipped: it
        would poison the partition forever otherwise.
        """
        await consumer.start()
        self._consumers.append(consumer)
        async for msg in consumer:
            try:
                envelope = decode_envelope(msg.value)
            except Exception:
                log.exception(
                    "malformed envelope on %s partition=%s offset=%s",
                    msg.topic,
                    msg.partition,
                    msg.offset,
                )
                await consumer.commit()
                continue
            yield envelope
            await consumer.commit()

    async def close(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None
        for consumer in self._consumers:
            await consumer.stop()
        self._consumers.clear()


__all__ = [
    "EVENTS_TOPIC_PATTERN",
    "TOPIC_EVENTS_PREFIX",
    "AiokafkaEventBus",
    "EventBus",
    "FanoutEventBus",
    "InMemoryEventBus",
    "decode_envelope",
    "encode_envelope",
    "tenant_events_topic",
]

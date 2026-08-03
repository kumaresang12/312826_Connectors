"""Aiokafka-backed ``Bus`` implementation.

The backend keeps the wire format the runtime-worker has used since
Phase 2: subjects map 1:1 to topic names (``cf.runs.orders`` is the
Kafka topic ``cf.runs.orders``). Deduplication is best-effort — the
producer is configured with ``enable_idempotence=True`` so retries
never duplicate a record with the same key, and callers set
``msg_id`` as the Kafka key when they want key-based partitioning.

Aiokafka is optional (installed via the ``[kafka]`` extra); the
import is deferred to ``__init__`` so ``import cf_bus`` stays cheap.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from cf_bus.envelope import EventEnvelope
from cf_bus.errors import BusBackendMissing

if TYPE_CHECKING:  # pragma: no cover - typing only
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

#: Maximum Kafka message size (bytes) this bus produces and consumes.
#:
#: Must stay in lockstep with ``runtime_worker.kafka.MAX_MESSAGE_BYTES`` and the
#: broker's ``message.max.bytes`` / ``replica.fetch.max.bytes`` (both 10 MiB in
#: deploy/local/docker-compose.yaml), because this bus *republishes* what the
#: runtime plane produced. Left at aiokafka's 1 MiB default, anything the
#: runtime legitimately emitted above that size is consumed here and then fails
#: to publish onward — and since the failed publish never commits the offset,
#: the message is redelivered forever, wedging the consumer group in a
#: rebalance loop rather than failing visibly. That is not hypothetical: an
#: ``aws-s3.sync_objects`` result with ``include_body`` hydrated serialises to
#: well over 1 MiB from a handful of ordinary documents.
MAX_MESSAGE_BYTES = 10 * 1024 * 1024


def _require_aiokafka() -> None:
    try:
        import aiokafka  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise BusBackendMissing(
            "aiokafka is not installed — install the `[kafka]` extra "
            "(`uv pip install 'cf-bus[kafka]'`) to use AiokafkaBus."
        ) from exc


class AiokafkaBus:
    """Bus backend that maps subjects to Kafka topics 1:1."""

    def __init__(self, *, bootstrap_servers: str) -> None:
        _require_aiokafka()
        self._bootstrap = bootstrap_servers
        self._producer: AIOKafkaProducer | None = None
        self._consumers: list[AIOKafkaConsumer] = []
        self._closed = False

    # ------------------------------------------------------------------
    # Bus protocol
    # ------------------------------------------------------------------

    async def publish(self, envelope: EventEnvelope) -> None:
        if self._closed:
            raise RuntimeError("AiokafkaBus is closed")
        producer = await self._ensure_producer()
        key = envelope.msg_id.encode("utf-8") if envelope.msg_id else None
        headers = self._encode_headers(envelope)
        await producer.send_and_wait(
            envelope.subject,
            value=envelope.payload,
            key=key,
            headers=headers,
        )

    def subscribe(
        self,
        subject: str,
        *,
        group: str | None = None,
    ) -> AsyncIterator[EventEnvelope]:
        return self._iterate(subject, group)

    async def close(self) -> None:
        self._closed = True
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None
        for consumer in self._consumers:
            await consumer.stop()
        self._consumers.clear()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _ensure_producer(self) -> AIOKafkaProducer:
        if self._producer is not None:
            return self._producer
        from aiokafka import AIOKafkaProducer

        producer = AIOKafkaProducer(
            bootstrap_servers=self._bootstrap,
            enable_idempotence=True,
            acks="all",
            max_request_size=MAX_MESSAGE_BYTES,
        )
        await producer.start()
        self._producer = producer
        return producer

    async def _iterate(
        self, subject: str, group: str | None
    ) -> AsyncIterator[EventEnvelope]:
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            subject,
            bootstrap_servers=self._bootstrap,
            group_id=group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            # Match the producer ceiling: a message this bus can publish must
            # also be fetchable, or a large record stalls the partition.
            max_partition_fetch_bytes=MAX_MESSAGE_BYTES,
            fetch_max_bytes=MAX_MESSAGE_BYTES,
        )
        await consumer.start()
        self._consumers.append(consumer)
        try:
            async for msg in consumer:
                yield EventEnvelope(
                    subject=msg.topic,
                    payload=msg.value or b"",
                    msg_id=msg.key.decode("utf-8") if msg.key else None,
                    headers=self._decode_headers(msg.headers or ()),
                )
                # Post-yield commit — at-least-once, mirrors runtime-worker.
                await consumer.commit()
        finally:
            await consumer.stop()
            if consumer in self._consumers:
                self._consumers.remove(consumer)

    @staticmethod
    def _encode_headers(envelope: EventEnvelope) -> list[tuple[str, bytes]]:
        headers: list[tuple[str, bytes]] = [
            (k, v.encode("utf-8")) for k, v in envelope.headers.items()
        ]
        if envelope.msg_id:
            # Mirror JetStream: expose msg-id as a header too so consumers
            # that don't inspect keys still see it.
            headers.append(("Nats-Msg-Id", envelope.msg_id.encode("utf-8")))
        return headers

    @staticmethod
    def _decode_headers(raw: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for pair in raw:
            k, v = pair  # aiokafka gives (str, bytes)
            if k == "Nats-Msg-Id":
                # msg_id is surfaced separately on the envelope.
                continue
            try:
                out[k] = v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else str(v)
            except UnicodeDecodeError:
                out[k] = ""
        return out


# Silence "asyncio unused" warning under linters that flag star-imports;
# the helper is kept available for future backpressure work.
_ = asyncio


__all__ = ["AiokafkaBus"]

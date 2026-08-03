"""Kafka adapters for retry-orchestrator.

Reuses the runtime-worker wire contract wholesale — topic helpers and the
request/DLQ encoders — so this service reads exactly what the scheduler
writes to ``cf.runs.*`` and the worker writes to ``cf.results.*``, and its
dead-letters are byte-compatible with what ``dlq-replay`` already ingests.

``aiokafka`` is imported lazily (mirroring ``runtime_worker.kafka``) so the
package imports cleanly without the broker client — ``--check`` and the
unit tests never touch Kafka.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING

from runtime_worker import RunRequest, RunResult
from runtime_worker.kafka import (
    dlq_topic,
    encode_dlq,
    encode_request,
    results_topic,
    runs_topic,
)

if TYPE_CHECKING:  # pragma: no cover - types only
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

log = logging.getLogger(__name__)


def _require_aiokafka() -> None:
    try:
        import aiokafka  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise RuntimeError(
            "aiokafka is not installed — install the `[kafka]` extra to use "
            "the Kafka adapters."
        ) from exc


def decode_result(payload: bytes) -> RunResult:
    """Deserialise a ``cf.results.*`` message into a ``RunResult``."""
    return RunResult.model_validate(json.loads(payload.decode("utf-8")))


class KafkaConsumerLoop:
    """Consumes one topic family and dispatches each message to a handler.

    Manual commit *after* the handler returns keeps at-least-once
    semantics: a crash mid-handling replays the message. ``latest`` offset
    reset means a fresh boot only tracks NEW traffic — the orchestrator
    deliberately does not replay the entire historical topic (which would
    cache long-completed runs it can never evict).
    """

    __slots__ = ("_bootstrap", "_consumer", "_decode", "_group_id", "_topics")

    def __init__(
        self,
        *,
        bootstrap_servers: str,
        group_id: str,
        topics: Iterable[str],
    ) -> None:
        _require_aiokafka()
        self._bootstrap = bootstrap_servers
        self._group_id = group_id
        self._topics = tuple(topics)
        if not self._topics:
            raise ValueError("KafkaConsumerLoop requires at least one topic")
        self._consumer: AIOKafkaConsumer | None = None

    async def _ensure_started(self) -> AIOKafkaConsumer:
        if self._consumer is not None:
            return self._consumer
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            *self._topics,
            bootstrap_servers=self._bootstrap,
            group_id=self._group_id,
            enable_auto_commit=False,
            auto_offset_reset="latest",
        )
        await consumer.start()
        self._consumer = consumer
        return consumer

    async def run(self, handler: Callable[[bytes], Awaitable[None]]) -> None:
        consumer = await self._ensure_started()
        async for msg in consumer:
            try:
                await handler(msg.value)
            except Exception:
                # A poison message must not wedge the loop. Log, commit past
                # it, and keep serving — the run stays un-retried, which is
                # no worse than the pre-A-P2 baseline for that one message.
                log.exception(
                    "handler failed for %s partition=%s offset=%s",
                    msg.topic,
                    msg.partition,
                    msg.offset,
                )
            await consumer.commit()

    async def close(self) -> None:
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None


class KafkaPublisher:
    """Publishes re-enqueues to ``cf.runs.*`` and dead-letters to ``cf.dlq.*``.

    Satisfies :class:`retry_orchestrator.orchestrator.Publisher`. Idempotent
    producer so a network retry does not duplicate a re-enqueue.
    """

    __slots__ = ("_bootstrap", "_producer")

    def __init__(self, *, bootstrap_servers: str) -> None:
        _require_aiokafka()
        self._bootstrap = bootstrap_servers
        self._producer: AIOKafkaProducer | None = None

    async def _ensure_started(self) -> AIOKafkaProducer:
        if self._producer is not None:
            return self._producer
        from aiokafka import AIOKafkaProducer

        producer = AIOKafkaProducer(
            bootstrap_servers=self._bootstrap,
            enable_idempotence=True,
            acks="all",
        )
        await producer.start()
        self._producer = producer
        return producer

    async def publish_run(self, request: RunRequest) -> None:
        producer = await self._ensure_started()
        await producer.send_and_wait(
            runs_topic(request.connector),
            value=encode_request(request),
            key=request.run_id.encode("utf-8"),
        )

    async def publish_dlq(self, request: RunRequest, result: RunResult) -> None:
        producer = await self._ensure_started()
        await producer.send_and_wait(
            dlq_topic(request.connector),
            value=encode_dlq(request, result),
            key=request.run_id.encode("utf-8"),
        )

    async def close(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None


def runs_topics(connectors: Iterable[str]) -> tuple[str, ...]:
    return tuple(runs_topic(c) for c in connectors)


def results_topics(connectors: Iterable[str]) -> tuple[str, ...]:
    return tuple(results_topic(c) for c in connectors)


__all__ = [
    "KafkaConsumerLoop",
    "KafkaPublisher",
    "decode_result",
    "results_topics",
    "runs_topics",
]

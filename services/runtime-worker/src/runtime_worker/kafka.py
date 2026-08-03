"""Kafka-backed ``Source`` and ``Sink`` for the runtime worker.

Wire protocol
-------------
- **Requests** (scheduler \u2192 worker): topic ``cf.runs.{connector}``, one
  ``RunRequest`` per message, JSON-serialised. The connector name is
  in the topic so each worker deployment subscribes only to the
  connectors it hosts \u2014 no in-process routing by name.
- **Results** (worker \u2192 downstream): topic ``cf.results.{connector}``,
  one ``RunResult`` per message. ``ok`` and ``retryable_error`` results
  both land here; the scheduler decides whether a retryable result
  gets re-enqueued.
- **DLQ**: topic ``cf.dlq.{connector}``. Terminal errors and unknown
  connectors go here with the original ``RunRequest`` alongside the
  failed ``RunResult`` for post-mortem.

All topic names are lowercase and dot-separated to match the Kafka
naming convention already in use for the schema registry (ADR-0007).

Availability
------------
``aiokafka`` is an *optional* dependency behind the ``[kafka]`` extra
on ``runtime-worker``. Importing this module is safe with or without
it \u2014 the client constructors raise ``RuntimeError`` if the extra is
missing. Tests that exercise Kafka paths skip themselves via
``importlib.util.find_spec``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterable
from typing import TYPE_CHECKING, Any

from cf_telemetry import KAFKA_CONSUMER_LAG

from runtime_worker.bus import RunRequest, RunResult

if TYPE_CHECKING:  # pragma: no cover - types only
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

_SERVICE = "runtime-worker"

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Topic naming
# ---------------------------------------------------------------------------


TOPIC_RUNS_PREFIX = "cf.runs."
TOPIC_RESULTS_PREFIX = "cf.results."
TOPIC_DLQ_PREFIX = "cf.dlq."

#: Maximum Kafka message size (bytes) the runtime plane produces/consumes.
#: aiokafka defaults both ``max_request_size`` (producer) and
#: ``max_partition_fetch_bytes`` (consumer) to 1 MiB, which a legitimate
#: ``RunResult`` can exceed — e.g. ``github.list_pull_requests`` returning a
#: page of 100 rich PR objects serialises to ~1.3 MB. We raise the ceiling to
#: 10 MiB here; the broker (``message.max.bytes`` / ``replica.fetch.max.bytes``)
#: and the control-plane results consumer are aligned to the same value so a
#: large result flows end-to-end instead of poisoning the worker in a crash
#: loop (the failed publish never commits the offset → the message is redelivered
#: forever).
MAX_MESSAGE_BYTES = 10 * 1024 * 1024


def runs_topic(connector: str) -> str:
    """Kafka topic that carries ``RunRequest`` messages for ``connector``."""
    return f"{TOPIC_RUNS_PREFIX}{connector}"


def results_topic(connector: str) -> str:
    """Kafka topic that carries ``RunResult`` messages for ``connector``."""
    return f"{TOPIC_RESULTS_PREFIX}{connector}"


def dlq_topic(connector: str) -> str:
    """Kafka topic that carries DLQ entries for ``connector``."""
    return f"{TOPIC_DLQ_PREFIX}{connector}"


# ---------------------------------------------------------------------------
# Serialisation helpers \u2014 module-level so tests can exercise them
# without spinning up Kafka.
# ---------------------------------------------------------------------------


def encode_request(request: RunRequest) -> bytes:
    """Serialise a ``RunRequest`` to bytes for the Kafka wire."""
    # `mode="json"` makes datetimes serialise as ISO 8601 strings so the
    # consumer can round-trip without a custom decoder.
    return json.dumps(request.model_dump(mode="json")).encode("utf-8")


def decode_request(payload: bytes) -> RunRequest:
    """Deserialise a Kafka message body into a ``RunRequest``.

    Validation errors surface as ``pydantic.ValidationError`` \u2014 the
    caller (the source's ``stream()`` loop) decides whether to skip
    the message or fail the worker.
    """
    return RunRequest.model_validate(json.loads(payload.decode("utf-8")))


def encode_result(result: RunResult) -> bytes:
    return json.dumps(result.model_dump(mode="json")).encode("utf-8")


def encode_dlq(request: RunRequest, result: RunResult) -> bytes:
    """Serialise a DLQ envelope carrying both the request and the failure."""
    envelope: dict[str, Any] = {
        "request": request.model_dump(mode="json"),
        "result": result.model_dump(mode="json"),
    }
    return json.dumps(envelope).encode("utf-8")


# ---------------------------------------------------------------------------
# Kafka Source
# ---------------------------------------------------------------------------


def _require_aiokafka() -> None:
    """Raise a helpful error if ``aiokafka`` isn't installed."""
    try:
        import aiokafka  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised in tests via monkeypatch
        raise RuntimeError(
            "aiokafka is not installed \u2014 install the `[kafka]` extra "
            "(`uv pip install 'runtime-worker[kafka]'`) to use Kafka source/sinks."
        ) from exc


class KafkaSource:
    """Consumes ``RunRequest`` messages from one or more Kafka topics.

    The consumer subscribes to ``cf.runs.{connector}`` for each hosted
    connector. Offsets are committed after every message that ``stream()``
    yields, so at-least-once delivery holds even if the process is killed
    mid-processing (the platform's default semantic per ADR-0003).
    """

    __slots__ = ("_bootstrap", "_consumer", "_group_id", "_topics")

    def __init__(
        self,
        *,
        bootstrap_servers: str,
        group_id: str,
        connectors: Iterable[str],
    ) -> None:
        _require_aiokafka()
        self._bootstrap = bootstrap_servers
        self._group_id = group_id
        self._topics = tuple(runs_topic(c) for c in connectors)
        if not self._topics:
            raise ValueError("KafkaSource requires at least one connector name")
        self._consumer: AIOKafkaConsumer | None = None

    async def _ensure_started(self) -> AIOKafkaConsumer:
        if self._consumer is not None:
            return self._consumer
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            *self._topics,
            bootstrap_servers=self._bootstrap,
            group_id=self._group_id,
            # We commit manually after each yielded message to keep
            # at-least-once semantics under process crashes.
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            # Allow large child ``RunRequest`` fan-outs (see MAX_MESSAGE_BYTES).
            max_partition_fetch_bytes=MAX_MESSAGE_BYTES,
            fetch_max_bytes=MAX_MESSAGE_BYTES,
        )
        await consumer.start()
        self._consumer = consumer
        return consumer

    async def stream(self) -> AsyncIterator[RunRequest]:
        consumer = await self._ensure_started()
        try:
            async for msg in consumer:
                try:
                    request = decode_request(msg.value)
                except Exception:
                    log.exception(
                        "malformed request on %s partition=%s offset=%s",
                        msg.topic,
                        msg.partition,
                        msg.offset,
                    )
                    await consumer.commit()
                    continue
                yield request
                # Commit AFTER the caller finishes processing the record.
                # In practice ``stream()`` is consumed by ``Worker._handle``
                # which awaits the executor before pulling the next item,
                # so this is post-processing commit — at-least-once safe.
                await consumer.commit()
                await self.record_lag()
        finally:
            # Consumer is closed via ``close()`` — do NOT close here
            # so the same source can be re-streamed if the caller
            # reconnects.
            pass

    async def close(self) -> None:
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None

    async def record_lag(self) -> None:
        """Refresh ``cf_kafka_consumer_lag`` for every assigned partition.

        Uses the consumer's ``highwater`` (last-known broker offset) and
        ``position`` (next-to-consume) to compute lag per topic-partition.
        Called from the ``stream()`` loop after each successful commit so
        the gauge tracks the actual consumer position without a separate
        polling task. Any error is swallowed — lag is a signal, not a
        contract, and a broker glitch must not stall the worker loop.
        """
        consumer = self._consumer
        if consumer is None:
            return
        try:
            assigned = consumer.assignment()
            for tp in assigned:
                highwater = consumer.highwater(tp)
                position = await consumer.position(tp)
                if highwater is None or position is None:
                    continue
                lag = max(0, int(highwater) - int(position))
                KAFKA_CONSUMER_LAG.labels(
                    _SERVICE,
                    self._group_id,
                    tp.topic,
                    str(tp.partition),
                ).set(lag)
        except Exception:  # pragma: no cover - defensive
            log.debug("kafka lag refresh failed", exc_info=True)


    # ---------------------------------------------------------------------------
    # Kafka Sink
# ---------------------------------------------------------------------------


class KafkaSink:
    """Publishes ``RunResult`` and DLQ envelopes to Kafka.

    A single producer instance backs both ``emit_result`` and
    ``emit_dlq`` \u2014 aiokafka producers are thread-safe under asyncio and
    reusing one avoids the connection-per-topic pathology.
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
            # Use idempotent produce so retries don't create duplicate
            # DLQ entries under network flakiness.
            enable_idempotence=True,
            acks="all",
            # A large ``RunResult`` (e.g. a page of rich GitHub PRs) can exceed
            # aiokafka's 1 MiB default and crash-loop the worker — see
            # MAX_MESSAGE_BYTES.
            max_request_size=MAX_MESSAGE_BYTES,
        )
        await producer.start()
        self._producer = producer
        return producer

    async def emit_result(self, result: RunResult) -> None:
        producer = await self._ensure_started()
        await producer.send_and_wait(
            results_topic(result.connector),
            value=encode_result(result),
            key=result.run_id.encode("utf-8"),
        )

    async def emit_dlq(self, request: RunRequest, result: RunResult) -> None:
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


# ---------------------------------------------------------------------------
# Kafka child-run dispatcher (A-P5 partition fan-out)
# ---------------------------------------------------------------------------


class KafkaRunDispatcher:
    """Publishes fanned-out partition child ``RunRequest``s to ``cf.runs.*``.

    Satisfies :class:`runtime_worker.bus.ChildDispatcher`. Distinct from
    :class:`KafkaSource` (which *consumes* the runs topics) — this is the
    executor re-*producing* onto them, mirroring how the scheduler emits the
    original run. Keyed by the child ``run_id`` so a partition's messages keep a
    stable Kafka partition, and idempotent so a network retry does not duplicate
    a child.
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
            max_request_size=MAX_MESSAGE_BYTES,
        )
        await producer.start()
        self._producer = producer
        return producer

    async def dispatch(self, request: RunRequest) -> None:
        producer = await self._ensure_started()
        await producer.send_and_wait(
            runs_topic(request.connector),
            value=encode_request(request),
            key=request.run_id.encode("utf-8"),
        )

    async def close(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None


__all__ = [
    "TOPIC_DLQ_PREFIX",
    "TOPIC_RESULTS_PREFIX",
    "TOPIC_RUNS_PREFIX",
    "KafkaRunDispatcher",
    "KafkaSink",
    "KafkaSource",
    "decode_request",
    "dlq_topic",
    "encode_dlq",
    "encode_request",
    "encode_result",
    "results_topic",
    "runs_topic",
]
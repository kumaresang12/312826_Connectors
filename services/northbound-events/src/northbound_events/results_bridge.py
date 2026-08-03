"""Translate runtime run outcomes into tenant-facing events.

The runtime plane publishes ``RunResult`` messages to ``cf.results.*``
and dead-letter envelopes to ``cf.dlq.*``. Those are internal topics:
their schema is the runtime's business and tenants must not couple to
it. This module is the translation boundary described in
:mod:`cf_core.events` — it consumes both, maps each outcome to an
``EventEnvelope``, and publishes onto ``cf.events.{tenant}.{connector}``
where the webhook plane and tenant consumers can see it.

Why a local read-model
----------------------
The obvious implementation imports ``RunResult`` from runtime-worker.
We deliberately don't: that would make the events plane depend on the
whole runtime package (plugin loader, Vault client, connector SDK) to
read four fields, and it would couple the tenant-facing wire to the
internal one — the exact coupling this bridge exists to prevent.
:class:`RuntimeOutcome` is instead a minimal reader that validates only
what the mapping needs and ignores everything else, so the runtime can
evolve its message without breaking this consumer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from cf_core._base import CFModel
from cf_core.events import EventEnvelope
from pydantic import Field

from northbound_events.bus import MAX_MESSAGE_BYTES, EventBus

if TYPE_CHECKING:  # pragma: no cover - types only
    from aiokafka import AIOKafkaConsumer

log = logging.getLogger(__name__)

#: Both internal runtime topics. ``cf.results.*`` carries ``ok`` and
#: ``retryable_error``; ``cf.dlq.*`` carries ``terminal_error`` wrapped
#: in a ``{"request": ..., "result": ...}`` envelope. A tenant wants to
#: hear about all three, so we read both.
RUNTIME_TOPIC_PATTERN = r"^cf\.(results|dlq)\..+"

#: Used when a result predates ``connection_id`` on the wire. Every
#: current producer sets it; this only covers messages already in the
#: log at upgrade time. Attribution degrades to per-run rather than
#: per-connection, which costs partition affinity but loses no data.
UNKNOWN_CONNECTION = "unknown"

_METADATA_MAX_AGE_MS = 30_000

#: Backoff bounds for :func:`run_forever` when the bridge loop dies.
_RESTART_DELAY_BASE_SECONDS = 1.0
_RESTART_DELAY_MAX_SECONDS = 30.0


class RuntimeOutcome(CFModel):
    """The fields of a runtime result this bridge actually reads."""

    run_id: str = Field(..., min_length=1, max_length=128)
    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    capability: str = Field(..., min_length=1, max_length=64)
    status: str = Field(..., min_length=1)
    records: list[dict[str, Any]] = Field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None
    attempts: int = Field(default=1, ge=1)
    connection_id: str | None = None


def unwrap(body: dict[str, Any]) -> dict[str, Any]:
    """Return the result object, unwrapping a DLQ envelope if present.

    A dead-letter message is ``{"request": ..., "result": ...}``; a
    plain result is the result itself.
    """
    result = body.get("result")
    if isinstance(result, dict) and "request" in body:
        return result
    return body


def to_envelope(
    outcome: RuntimeOutcome,
    *,
    now: Callable[[], datetime] | None = None,
) -> EventEnvelope:
    """Map a runtime outcome onto the tenant-facing envelope.

    ``occurred_at`` is the time the bridge observed the outcome, not the
    time the run finished — the runtime result carries no completion
    timestamp. The difference is the queue latency, typically
    milliseconds.

    The dedupe key includes ``attempts`` because the retry orchestrator
    re-enqueues a failed run under its *original* ``run_id``. Keying on
    ``run_id`` alone would collapse the eventual success into the
    earlier failure, and the tenant would only ever hear that it broke.
    """
    clock = now or (lambda: datetime.now(UTC))
    return EventEnvelope(
        tenant_id=outcome.tenant,
        connection_id=outcome.connection_id or UNKNOWN_CONNECTION,
        connector=outcome.connector,
        capability=outcome.capability,
        occurred_at=clock(),
        payload={
            "run_id": outcome.run_id,
            "status": outcome.status,
            "attempts": outcome.attempts,
            "records": outcome.records,
            "error_type": outcome.error_type,
            "error_message": outcome.error_message,
        },
        idempotency_key=f"run:{outcome.run_id}:{outcome.attempts}",
    )


class ResultsBridge:
    """Consumes runtime outcomes and republishes them as events."""

    __slots__ = ("_bootstrap", "_bus", "_consumer", "_group", "_now", "_source")

    def __init__(
        self,
        *,
        bus: EventBus,
        bootstrap_servers: str,
        group: str,
        now: Callable[[], datetime] | None = None,
        source: Callable[[], AsyncIterator[RuntimeOutcome]] | None = None,
    ) -> None:
        self._bus = bus
        self._bootstrap = bootstrap_servers
        self._group = group
        self._now = now
        self._consumer: AIOKafkaConsumer | None = None
        # Injectable so the mapping and publish behaviour can be tested
        # without a broker, the same way the delivery worker takes a
        # transport.
        self._source = source if source is not None else self._kafka_stream

    async def run(self, *, max_events: int | None = None) -> int:
        """Drain runtime topics until cancelled. Returns events published."""
        published = 0
        async for outcome in self._source():
            envelope = to_envelope(outcome, now=self._now)
            await self._bus.publish(envelope)
            published += 1
            log.info(
                "run outcome published as event: run=%s tenant=%s %s.%s status=%s",
                outcome.run_id,
                outcome.tenant,
                outcome.connector,
                outcome.capability,
                outcome.status,
            )
            if max_events is not None and published >= max_events:
                break
        return published

    async def close(self) -> None:
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None

    async def _kafka_stream(self) -> AsyncIterator[RuntimeOutcome]:
        from aiokafka import AIOKafkaConsumer

        consumer = AIOKafkaConsumer(
            bootstrap_servers=self._bootstrap,
            group_id=self._group,
            enable_auto_commit=False,
            auto_offset_reset="latest",
            metadata_max_age_ms=_METADATA_MAX_AGE_MS,
            # The runtime plane produces up to MAX_MESSAGE_BYTES onto
            # cf.results.*; read at the same ceiling so a large result is
            # fetched in one go rather than stalling its partition.
            max_partition_fetch_bytes=MAX_MESSAGE_BYTES,
            fetch_max_bytes=MAX_MESSAGE_BYTES,
        )
        consumer.subscribe(pattern=RUNTIME_TOPIC_PATTERN)
        await consumer.start()
        self._consumer = consumer

        async for msg in consumer:
            outcome = self._decode(msg)
            if outcome is None:
                # Undecodable: commit and move on. Blocking the partition
                # on one malformed record would stall every tenant's
                # events behind it.
                await consumer.commit()
                continue
            yield outcome
            # Commit only after the publish returns, so a broker failure
            # replays the record instead of dropping the event.
            await consumer.commit()

    def _decode(self, msg: Any) -> RuntimeOutcome | None:
        try:
            body = json.loads(msg.value.decode("utf-8"))
            return RuntimeOutcome.model_validate(unwrap(body))
        except Exception:
            log.exception(
                "undecodable runtime outcome on %s partition=%s offset=%s",
                msg.topic,
                msg.partition,
                msg.offset,
            )
            return None


async def run_forever(
    bridge: ResultsBridge,
    *,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    max_restarts: int | None = None,
) -> None:
    """Supervise ``bridge``, restarting it with backoff after a crash.

    Uncommitted offsets mean a crash replays rather than drops, so the
    restart is safe to do blindly.
    """
    sleep_fn = sleep if sleep is not None else asyncio.sleep
    restarts = 0
    while True:
        try:
            await bridge.run()
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("results bridge crashed; restarting")

        if max_restarts is not None and restarts >= max_restarts:
            return
        delay = min(_RESTART_DELAY_MAX_SECONDS, _RESTART_DELAY_BASE_SECONDS * (2**restarts))
        restarts += 1
        await sleep_fn(delay)


@asynccontextmanager
async def bridge_lifespan(bridge: ResultsBridge | None) -> AsyncIterator[None]:
    """Run ``bridge`` in the background for the duration of the block."""
    if bridge is None:
        yield
        return

    task = asyncio.create_task(run_forever(bridge), name="results-bridge")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await bridge.close()


__all__ = [
    "RUNTIME_TOPIC_PATTERN",
    "UNKNOWN_CONNECTION",
    "ResultsBridge",
    "RuntimeOutcome",
    "bridge_lifespan",
    "run_forever",
    "to_envelope",
    "unwrap",
]

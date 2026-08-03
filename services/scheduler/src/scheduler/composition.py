"""Composition root for the scheduler process.

The scheduler needs three things at boot:

1. A :class:`~scheduler.buckets.BucketStore` (in-memory today; Redis
   arrives with the ``[redis]`` extra).
2. An ``accept`` callable that publishes accepted requests downstream
   — a Kafka producer publishing to ``cf.runs.{connector}`` in
   production, or an in-memory sink in dev / tests / ``--check``.
3. A :class:`~scheduler.service.SchedulerService` wired to the above.

All driven by :class:`SchedulerSettings` (``CF_SCHEDULER_`` env
prefix). Kept separate from ``__main__.py`` so the wiring is
exercisable from unit tests.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from runtime_worker import RunRequest
from runtime_worker.bus import InMemoryBus
from runtime_worker.kafka import KafkaSink

from scheduler.buckets import BucketStore, InMemoryBucketStore
from scheduler.service import SchedulerService
from scheduler.settings import SchedulerSettings

log = logging.getLogger(__name__)


AcceptFn = Callable[[RunRequest], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Composition:
    """Live objects backing a scheduler process."""

    settings: SchedulerSettings
    store: BucketStore
    service: SchedulerService
    accept: AcceptFn
    #: True when the downstream sink is an in-memory bus (dev / --check).
    in_memory: bool
    #: Kept so ``__main__`` can close the producer on shutdown; ``None``
    #: in the in-memory path.
    _kafka_sink: KafkaSink | None = None


def _build_accept(
    settings: SchedulerSettings,
) -> tuple[AcceptFn, bool, KafkaSink | None]:
    """Return ``(accept, in_memory, kafka_sink)`` from settings.

    * ``bus_backend='kafka'`` with a bootstrap URL ⇒ Kafka producer.
      Each accepted request is published to ``cf.runs.{connector}`` so
      a runtime-worker on the same broker consumes it.
    * Anything else ⇒ in-memory bus; requests are handed to the bus's
      ``submit`` for local dev / tests.
    """
    backend = settings.bus_backend.strip().lower()

    if backend == "kafka" and settings.kafka_bootstrap_servers:
        sink = KafkaSink(bootstrap_servers=settings.kafka_bootstrap_servers)

        async def _accept_kafka(request: RunRequest) -> None:
            # We reuse KafkaSink's producer path but publish onto the
            # requests topic rather than results — same JSON schema
            # (``RunRequest.model_dump(mode="json")``) that
            # ``runtime_worker.kafka.decode_request`` expects.
            from runtime_worker.kafka import encode_request, runs_topic

            producer = await sink._ensure_started()  # noqa: SLF001 - deliberate reuse
            await producer.send_and_wait(
                runs_topic(request.connector),
                value=encode_request(request),
                key=request.run_id.encode("utf-8"),
            )

        return _accept_kafka, False, sink

    bus = InMemoryBus()

    async def _accept_memory(request: RunRequest) -> None:
        await bus.submit(request)

    return _accept_memory, True, None


def build_composition(
    settings: SchedulerSettings | None = None,
) -> Composition:
    """Assemble a scheduler composition from ``settings``."""
    settings = settings or SchedulerSettings()

    store: BucketStore = InMemoryBucketStore()
    accept, in_memory, kafka_sink = _build_accept(settings)

    service = SchedulerService(
        accept=accept,
        store=store,
        capacity=settings.default_capacity,
        refill_rate=settings.default_refill_rate,
    )

    return Composition(
        settings=settings,
        store=store,
        service=service,
        accept=accept,
        in_memory=in_memory,
        _kafka_sink=kafka_sink,
    )


__all__ = ["AcceptFn", "Composition", "build_composition"]

"""Composition root for the retry-orchestrator process.

Assembles — from :class:`Settings` — the side-store (SQL when a database
URL is set, else in-memory), the backoff policy, the publisher, and the
two Kafka consumer loops, all wired into a :class:`RetryOrchestrator`.

Kept separate from ``__main__`` so the wiring is unit-testable and so
``--check`` can build everything without opening a Kafka connection.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cf_sdk.retry import RetryPolicy

from retry_orchestrator.orchestrator import (
    InMemoryPublisher,
    Publisher,
    RetryOrchestrator,
)
from retry_orchestrator.settings import Settings
from retry_orchestrator.store import InMemoryRetryStore, RetryStore

if TYPE_CHECKING:  # pragma: no cover - types only (avoid importing optional deps)
    from sqlalchemy.ext.asyncio import AsyncEngine

    from retry_orchestrator.kafka import KafkaConsumerLoop, KafkaPublisher

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Composition:
    """Live objects backing a retry-orchestrator process."""

    settings: Settings
    store: RetryStore
    publisher: Publisher
    orchestrator: RetryOrchestrator
    #: True when the downstream publisher is in-memory (dev / ``--check``).
    in_memory: bool
    #: Kept so ``__main__`` can dispose/close them on shutdown; ``None`` on
    #: the in-memory path.
    _engine: AsyncEngine | None = None
    _runs_consumer: KafkaConsumerLoop | None = None
    _results_consumer: KafkaConsumerLoop | None = None
    _kafka_publisher: KafkaPublisher | None = None


def _build_store(settings: Settings) -> tuple[RetryStore, AsyncEngine | None]:
    if settings.database_url:
        from retry_orchestrator.db.store import build_sql_store

        store, engine = build_sql_store(settings.database_url)
        return store, engine
    return InMemoryRetryStore(), None


def build_composition(settings: Settings | None = None) -> Composition:
    settings = settings or Settings()

    store, engine = _build_store(settings)
    policy = RetryPolicy(
        max_attempts=settings.max_attempts,
        base_delay=settings.base_delay_seconds,
        max_delay=settings.max_delay_seconds,
    )

    publisher: Publisher
    runs_consumer: KafkaConsumerLoop | None = None
    results_consumer: KafkaConsumerLoop | None = None
    kafka_publisher: KafkaPublisher | None = None
    in_memory = True

    if settings.kafka_bootstrap_servers and settings.connector_names:
        from retry_orchestrator.kafka import (
            KafkaConsumerLoop,
            KafkaPublisher,
            results_topics,
            runs_topics,
        )

        kafka_publisher = KafkaPublisher(
            bootstrap_servers=settings.kafka_bootstrap_servers
        )
        publisher = kafka_publisher
        runs_consumer = KafkaConsumerLoop(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.runs_group_id,
            topics=runs_topics(settings.connector_names),
        )
        results_consumer = KafkaConsumerLoop(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.results_group_id,
            topics=results_topics(settings.connector_names),
        )
        in_memory = False
    else:
        publisher = InMemoryPublisher()

    orchestrator = RetryOrchestrator(
        store=store,
        publisher=publisher,
        policy=policy,
        max_attempts=settings.max_attempts,
    )

    return Composition(
        settings=settings,
        store=store,
        publisher=publisher,
        orchestrator=orchestrator,
        in_memory=in_memory,
        _engine=engine,
        _runs_consumer=runs_consumer,
        _results_consumer=results_consumer,
        _kafka_publisher=kafka_publisher,
    )


__all__ = ["Composition", "build_composition"]

"""Builds the real components from settings.

Kept apart from ``app.py`` so the app stays trivially testable: tests
construct their own in-memory trio and never touch this module, while the
container gets AWS and SQL wiring without the app factory growing an
import of either.

Every heavyweight import is deferred. The service must remain importable
— and runnable in its in-memory form — without ``boto3`` or SQLAlchemy
installed, which is also what keeps the ``[aws]`` and ``[sql]`` extras
genuinely optional rather than decorative.
"""

from __future__ import annotations

import logging
from typing import Any

from southbound_events.dedup import InMemorySeenStore, SeenStore
from southbound_events.intake import EventSink
from southbound_events.settings import Settings
from southbound_events.sinks import HttpPublishSink, RecordingSink
from southbound_events.source import EventSource, InMemoryEventSource

logger = logging.getLogger(__name__)


def build_source(settings: Settings) -> EventSource:
    """SQS when a queue is configured, in-memory otherwise."""
    if not settings.queue_url:
        logger.warning(
            "no queue_url configured; using an in-memory source (dev only)"
        )
        return InMemoryEventSource()

    from southbound_events.source import SqsEventSource  # noqa: PLC0415

    return SqsEventSource(
        queue_url=settings.queue_url,
        region=settings.aws_region,
        role_arn=settings.role_arn,
        wait_seconds=settings.wait_seconds,
    )


def build_seen(settings: Settings) -> tuple[SeenStore, Any | None]:
    """Durable seen-store when a database is configured.

    Returns the store and the engine (or ``None``) so the caller can
    dispose the engine on shutdown.
    """
    if not settings.database_url:
        logger.warning(
            "no database_url configured; dedup is in-process only and will "
            "not survive a restart"
        )
        return InMemorySeenStore(capacity=settings.seen_store_capacity), None

    from southbound_events.db.store import build_sql_store  # noqa: PLC0415

    store, engine = build_sql_store(settings.database_url)
    return store, engine


def build_sink(settings: Settings) -> EventSink:
    """HTTP publish when configured, in-memory recorder otherwise."""
    if not settings.publish_base_url:
        logger.warning(
            "no publish_base_url configured; envelopes are recorded in "
            "memory and not published (dev only)"
        )
        return RecordingSink()
    return HttpPublishSink(base_url=settings.publish_base_url)


__all__ = ["build_seen", "build_sink", "build_source"]

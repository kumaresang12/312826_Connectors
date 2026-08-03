"""Composition root for the events plane.

Turns :class:`Settings` into a concrete :class:`EventBus`. Kept in its
own module — rather than inline in ``app.py`` — so the choice is
unit-testable without building a FastAPI app, matching the pattern used
by scheduler, runtime-worker and retry-orchestrator.

Constructing :class:`AiokafkaEventBus` does not open a socket: the
producer starts lazily on first publish. That keeps ``--check`` and
import-time health probes free of broker dependencies.
"""

from __future__ import annotations

import logging

from northbound_events.bus import AiokafkaEventBus, EventBus, InMemoryEventBus
from northbound_events.results_bridge import ResultsBridge
from northbound_events.settings import Settings

log = logging.getLogger(__name__)


def build_bus(settings: Settings | None = None) -> EventBus:
    """Return the bus described by ``settings``.

    A configured ``kafka_bootstrap_servers`` selects the durable Kafka
    bus; anything else falls back to the in-process bus. The fallback is
    deliberately loud, because an in-memory bus in a multi-process
    deployment silently drops every event once it has been counted as
    published.
    """
    settings = settings if settings is not None else Settings()

    bootstrap = (settings.kafka_bootstrap_servers or "").strip()
    if bootstrap:
        log.info("events bus: kafka (%s)", bootstrap)
        return AiokafkaEventBus(bootstrap_servers=bootstrap)

    log.warning(
        "events bus: in-memory — published envelopes are visible only to "
        "subscribers in this process and are lost on restart. Set "
        "CF_EVENTS_KAFKA_BOOTSTRAP_SERVERS for durable fan-out."
    )
    return InMemoryEventBus()


def build_results_bridge(settings: Settings, bus: EventBus) -> ResultsBridge | None:
    """Return the runtime→tenant bridge, or ``None`` if it can't run.

    Two ways it stays off: explicitly disabled, or no broker — the
    runtime topics it reads only exist on Kafka, so there is nothing to
    consume on the in-memory path.
    """
    if not settings.results_bridge_enabled:
        log.info("results bridge disabled by configuration")
        return None

    bootstrap = (settings.kafka_bootstrap_servers or "").strip()
    if not bootstrap:
        log.info("results bridge inert: no broker configured")
        return None

    return ResultsBridge(
        bus=bus,
        bootstrap_servers=bootstrap,
        group=settings.results_group_id,
    )


__all__ = ["build_bus", "build_results_bridge"]

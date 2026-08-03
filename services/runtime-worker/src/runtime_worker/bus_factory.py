"""Bus construction for the runtime worker.

Runtime workers used to import ``aiokafka`` directly. Phase 7 adds the
``cf_bus`` abstraction; this module keeps the wiring in one place so a
deployment can flip its backbone with ``CF_WORKER_BUS_BACKEND=nats``
without touching any connector code.

Backend selection:

- ``memory``  — ``InMemoryBus``; the default for tests and local dev
  when no broker URL is configured.
- ``kafka``   — ``AiokafkaBus``; drops the deployment onto the same
  Kafka topics the runtime-worker has published to since Phase 2.
- ``nats``    — ``NatsJetStreamBus``; per §0 of the requirements doc.

The factory is intentionally tiny — every backend is constructed with
just the endpoints it needs, so unit tests wire the fake without
touching this module.
"""

from __future__ import annotations

from typing import Literal, Protocol

from cf_bus import AiokafkaBus, Bus, InMemoryBus, NatsJetStreamBus


BusBackend = Literal["memory", "kafka", "nats"]


class _BusSettings(Protocol):
    """Structural subset of ``WorkerSettings`` needed to build a bus."""

    bus_backend: str
    kafka_bootstrap_servers: str
    nats_servers: str


def build_bus(settings: _BusSettings) -> Bus:
    """Return the ``Bus`` implementation named by ``settings.bus_backend``.

    Raises ``ValueError`` if the backend name is unknown or a required
    endpoint is empty.
    """
    backend = settings.bus_backend.strip().lower()
    if backend == "memory":
        return InMemoryBus()
    if backend == "kafka":
        if not settings.kafka_bootstrap_servers:
            raise ValueError(
                "bus_backend='kafka' requires kafka_bootstrap_servers to be set"
            )
        return AiokafkaBus(bootstrap_servers=settings.kafka_bootstrap_servers)
    if backend == "nats":
        if not settings.nats_servers:
            raise ValueError(
                "bus_backend='nats' requires nats_servers to be set"
            )
        return NatsJetStreamBus(servers=settings.nats_servers)
    raise ValueError(f"unknown bus_backend: {backend!r}")


__all__ = ["BusBackend", "build_bus"]

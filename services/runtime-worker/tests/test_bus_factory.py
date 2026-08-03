"""Tests for the Phase 7 bus factory in the runtime worker.

Exercises the ``build_bus`` selector: memory / kafka / nats / bad name.
Does not touch a broker — Kafka and NATS backends succeed at
construction without opening a socket in this project's setup.
"""

from __future__ import annotations

import importlib.util

import pytest
from cf_bus import AiokafkaBus, InMemoryBus, NatsJetStreamBus
from runtime_worker import build_bus
from runtime_worker.settings import WorkerSettings


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def test_build_bus_memory_default_when_empty() -> None:
    s = WorkerSettings(bus_backend="memory")
    bus = build_bus(s)
    assert isinstance(bus, InMemoryBus)


def test_build_bus_kafka_requires_bootstrap() -> None:
    s = WorkerSettings(bus_backend="kafka", kafka_bootstrap_servers="")
    with pytest.raises(ValueError, match="kafka_bootstrap_servers"):
        build_bus(s)


def test_build_bus_nats_requires_servers() -> None:
    s = WorkerSettings(bus_backend="nats", nats_servers="")
    with pytest.raises(ValueError, match="nats_servers"):
        build_bus(s)


def test_build_bus_rejects_unknown_backend() -> None:
    # The pydantic pattern already blocks unknown backends at settings-level;
    # we go through the factory directly to test its own defence in depth.
    class _S:
        bus_backend = "rabbitmq"
        kafka_bootstrap_servers = ""
        nats_servers = ""

    with pytest.raises(ValueError, match="unknown bus_backend"):
        build_bus(_S())  # type: ignore[arg-type]


@pytest.mark.skipif(not _has("aiokafka"), reason="aiokafka not installed")
def test_build_bus_kafka_returns_aiokafka_backend() -> None:
    s = WorkerSettings(
        bus_backend="kafka", kafka_bootstrap_servers="broker-0:9092"
    )
    bus = build_bus(s)
    assert isinstance(bus, AiokafkaBus)


@pytest.mark.skipif(not _has("nats"), reason="nats-py not installed")
def test_build_bus_nats_returns_jetstream_backend() -> None:
    s = WorkerSettings(bus_backend="nats", nats_servers="nats://nats-0:4222")
    bus = build_bus(s)
    assert isinstance(bus, NatsJetStreamBus)


def test_settings_rejects_bad_backend_name() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        WorkerSettings(bus_backend="rabbitmq")

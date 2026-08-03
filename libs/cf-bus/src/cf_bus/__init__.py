"""Cross-backend event-bus abstraction for the connector framework.

Phase 7 introduces `cf_bus` to unify the way the runtime plane, the
scheduler, and the DLQ-replay service publish and consume events.
Historically each service imported `aiokafka` directly; this module
gives them a single seam that also fits NATS JetStream, which the
requirements doc pins as the eventual backbone.

Public surface:

- ``EventEnvelope``       — the on-the-wire message shape.
- ``Bus``                 — protocol every backend implements.
- ``InMemoryBus``         — deterministic fake used in tests.
- ``AiokafkaBus``         — Kafka backend (deferred aiokafka import).
- ``NatsJetStreamBus``    — JetStream backend (deferred nats-py import).
- ``StreamSpec``          — declarative JetStream layout, with
  ``provision`` to apply it idempotently.
- ``BusBackendMissing``   — raised when an optional extra isn't
  installed at construction time.

Everything else is an implementation detail.
"""

from __future__ import annotations

from cf_bus.envelope import EventEnvelope
from cf_bus.errors import BusBackendMissing, BusError
from cf_bus.layout import StreamSpec, connector_streams, provision
from cf_bus.memory import InMemoryBus
from cf_bus.protocol import Bus

# Backends are imported lazily so `import cf_bus` never pulls
# aiokafka / nats-py. Tests and callers ``from cf_bus import AiokafkaBus``
# just like the rest of the surface; the ImportError only surfaces if
# the caller actually constructs a backend whose extra is missing.
from cf_bus.aiokafka_backend import AiokafkaBus
from cf_bus.nats_backend import NatsJetStreamBus

__all__ = [
    "AiokafkaBus",
    "Bus",
    "BusBackendMissing",
    "BusError",
    "EventEnvelope",
    "InMemoryBus",
    "NatsJetStreamBus",
    "StreamSpec",
    "connector_streams",
    "provision",
]

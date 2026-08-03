"""Exception types raised by cf_bus."""

from __future__ import annotations


class BusError(RuntimeError):
    """Base class for every cf_bus failure."""


class BusBackendMissing(BusError):
    """Raised when a backend is instantiated without its optional extra.

    ``AiokafkaBus`` requires the ``[kafka]`` extra; ``NatsJetStreamBus``
    requires the ``[nats]`` extra. Import errors are deferred to
    construction so `import cf_bus` never fails.
    """


__all__ = ["BusBackendMissing", "BusError"]

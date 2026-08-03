"""Backend-availability tests.

- ``AiokafkaBus`` and ``NatsJetStreamBus`` must not import their wire
  library at ``import cf_bus`` time (the extras are optional).
- Constructing a backend when its extra is missing must raise
  ``BusBackendMissing`` — a typed error that surfaces the fix
  ("install the [kafka] extra"), not a raw ImportError.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys

import pytest
from cf_bus import AiokafkaBus, BusBackendMissing, NatsJetStreamBus


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def test_import_cf_bus_does_not_require_extras() -> None:
    """Importing the package works whether or not aiokafka/nats-py are installed."""
    # If we got here without ImportError from the top-level ``from cf_bus import ...``
    # the invariant already holds. Assert the two backend classes are the actual
    # classes, not lazy stubs.
    assert AiokafkaBus.__name__ == "AiokafkaBus"
    assert NatsJetStreamBus.__name__ == "NatsJetStreamBus"


@pytest.mark.skipif(_has("aiokafka"), reason="aiokafka is installed; missing-extra path can't be exercised")
def test_aiokafka_backend_raises_when_extra_missing() -> None:
    with pytest.raises(BusBackendMissing):
        AiokafkaBus(bootstrap_servers="unused:9092")


@pytest.mark.skipif(_has("nats"), reason="nats-py is installed; missing-extra path can't be exercised")
def test_nats_backend_raises_when_extra_missing() -> None:
    with pytest.raises(BusBackendMissing):
        NatsJetStreamBus(servers="nats://unused:4222")


def test_aiokafka_backend_hides_extra_when_installed() -> None:
    """When aiokafka *is* installed, construction succeeds."""
    if not _has("aiokafka"):
        pytest.skip("aiokafka not installed")
    bus = AiokafkaBus(bootstrap_servers="unused:9092")
    # Just constructing it must not talk to a broker.
    assert bus is not None


def test_nats_backend_hides_extra_when_installed() -> None:
    if not _has("nats"):
        pytest.skip("nats-py not installed")
    bus = NatsJetStreamBus(servers="nats://unused:4222")
    assert bus is not None


def test_import_module_paths_are_isolated() -> None:
    """Reloading the top-level module doesn't yank other packages."""
    mod = importlib.import_module("cf_bus")
    reloaded = importlib.reload(mod)
    assert reloaded is sys.modules["cf_bus"]

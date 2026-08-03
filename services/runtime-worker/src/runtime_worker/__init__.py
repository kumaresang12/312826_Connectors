"""runtime-worker \u2014 executes connector plugins per the canonical contract.

Public surface (Slice 2.3):

- ``PluginLoader`` \u2014 discovers connector plugins via
  ``importlib.metadata`` entry points in the ``connector_framework.plugins``
  group.
- ``Executor`` \u2014 drives one plugin through ``validate \u2192 plan \u2192
  execute \u2192 checkpoint`` for a single ``RunRequest``.
- ``Worker`` \u2014 async loop that pulls run requests from a ``Source``,
  hands them to ``Executor``, and writes results to a ``Sink``. In
  Slice 2.3 both sides are in-memory; Kafka lands in Slice 2.4.
- ``InMemoryBus`` \u2014 lightweight fake bus for tests and local runs.
"""

from runtime_worker.bus import (
    ChildDispatcher,
    InMemoryBus,
    RunRequest,
    RunResult,
    Sink,
    Source,
)
from runtime_worker.bus_factory import BusBackend, build_bus
from runtime_worker.executor import Executor
from runtime_worker.kafka import (
    KafkaRunDispatcher,
    KafkaSink,
    KafkaSource,
    dlq_topic,
    results_topic,
    runs_topic,
)
from runtime_worker.loader import PluginLoader, PluginLoadError
from runtime_worker.secrets import (
    SecretURIError,
    StaticTokenProvider,
    TokenProvider,
    VaultSecretResolver,
    parse_vault_uri,
)
from runtime_worker.worker import Worker

__all__ = [
    "BusBackend",
    "ChildDispatcher",
    "Executor",
    "InMemoryBus",
    "KafkaRunDispatcher",
    "KafkaSink",
    "KafkaSource",
    "PluginLoadError",
    "PluginLoader",
    "RunRequest",
    "RunResult",
    "SecretURIError",
    "Sink",
    "Source",
    "StaticTokenProvider",
    "TokenProvider",
    "VaultSecretResolver",
    "Worker",
    "build_bus",
    "dlq_topic",
    "parse_vault_uri",
    "results_topic",
    "runs_topic",
]

__version__ = "0.1.0"

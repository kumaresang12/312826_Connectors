"""Composition root for the runtime-worker process.

The worker is deliberately just a wiring problem at boot: pick a bus
backend, wire a plugin loader, an executor with the right secret
resolver, and hand the whole thing to :class:`Worker`. Everything
below reads from :class:`WorkerSettings` (env-driven, ``CF_WORKER_``
prefix) so the container has zero code-level decisions.

Split from ``__main__.py`` so the wiring can be exercised from unit
tests without spawning a process.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from cf_sdk import SecretResolver

from runtime_worker.bus import ChildDispatcher, InMemoryBus, Sink, Source
from runtime_worker.executor import Executor
from runtime_worker.kafka import KafkaRunDispatcher, KafkaSink, KafkaSource
from runtime_worker.loader import PluginLoader
from runtime_worker.secrets import (
    StaticTokenProvider,
    TokenProvider,
    VaultSecretResolver,
)
from runtime_worker.settings import WorkerSettings
from runtime_worker.worker import Worker

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Composition:
    """The set of live objects backing a worker process.

    Exposed so ``__main__`` can start / stop the source + sink cleanly
    on shutdown, and so unit tests can assert *which* implementations
    the settings selected without booting the loop.
    """

    settings: WorkerSettings
    loader: PluginLoader
    executor: Executor
    source: Source
    sink: Sink
    #: A-P5 partition fan-out: where a coordinator run re-enqueues its per-
    #: partition children. In-memory ⇒ the bus itself; Kafka ⇒ a
    #: :class:`KafkaRunDispatcher` producing back onto ``cf.runs.*``.
    child_dispatcher: ChildDispatcher
    worker: Worker
    #: True when the process picked the in-memory bus (used by ``--check``
    #: to skip Kafka connectivity assertions).
    in_memory: bool


def _split_csv(value: str) -> tuple[str, ...]:
    """Turn a comma-separated env value into a tuple of non-empty tokens."""
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _build_secret_resolver(settings: WorkerSettings) -> SecretResolver | None:
    """Return a ``SecretResolver`` when Vault is configured; else ``None``.

    ``None`` lets :class:`Executor` fall back to its
    ``InMemorySecretResolver`` default, which is the right behaviour
    for local dev where no ``vault_broker_url`` is set.
    """
    if not settings.vault_broker_url:
        return None
    if not settings.vault_broker_token:
        raise ValueError(
            "CF_WORKER_VAULT_BROKER_URL is set but "
            "CF_WORKER_VAULT_BROKER_TOKEN is empty; refusing to boot with an "
            "unauthenticated Vault client"
        )
    token_provider: TokenProvider = StaticTokenProvider(settings.vault_broker_token)
    return VaultSecretResolver(
        url=settings.vault_broker_url,
        token_provider=token_provider,
    )


def _build_source_and_sink(
    settings: WorkerSettings,
) -> tuple[Source, Sink, ChildDispatcher, bool]:
    """Return ``(source, sink, child_dispatcher, in_memory)`` based on ``settings``.

    * ``bus_backend='memory'`` OR ``bus_backend='kafka'`` with empty
      bootstrap servers ⇒ in-memory bus (single process, tests / dev).
    * ``bus_backend='kafka'`` with bootstrap servers ⇒ Kafka source+sink
      subscribed to ``cf.runs.{connector}`` for every configured
      connector.
    * ``bus_backend='nats'`` is declared in settings but not yet
      supported at this level — falls back to in-memory with a warning
      so a misconfigured env doesn't crash the container silently.
    """
    backend = settings.bus_backend.strip().lower()

    if backend == "kafka" and settings.kafka_bootstrap_servers:
        connectors = settings.kafka_connectors
        if not connectors:
            raise ValueError(
                "CF_WORKER_BUS_BACKEND=kafka requires "
                "CF_WORKER_KAFKA_CONNECTORS to list at least one connector"
            )
        source: Source = KafkaSource(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            group_id=settings.kafka_group_id,
            connectors=connectors,
        )
        sink: Sink = KafkaSink(bootstrap_servers=settings.kafka_bootstrap_servers)
        # A-P5: coordinator runs re-enqueue partition children back onto
        # ``cf.runs.*`` via a dedicated producer so any worker replica hosting
        # the connector picks them up.
        dispatcher: ChildDispatcher = KafkaRunDispatcher(
            bootstrap_servers=settings.kafka_bootstrap_servers
        )
        return source, sink, dispatcher, False

    if backend == "nats":
        log.warning(
            "bus_backend='nats' is declared in settings but the runtime "
            "worker's __main__ does not yet wire NATS source/sink; falling "
            "back to InMemoryBus. This is safe for --check but the "
            "container will process zero real requests."
        )

    # Fallback: an InMemoryBus can serve as Source, Sink AND ChildDispatcher
    # because it implements all three protocols. This keeps `--check` and
    # single-node dev green when no broker is configured, and lets a
    # coordinator's partition children loop back into the same queue.
    bus = InMemoryBus()
    return bus, bus, bus, True


def build_composition(
    settings: WorkerSettings | None = None,
    *,
    discover_plugins: bool = True,
) -> Composition:
    """Assemble the runtime-worker composition from ``settings``.

    Parameters
    ----------
    settings
        Falls back to a freshly-loaded :class:`WorkerSettings` (which
        reads env vars). Passing an explicit value is how unit tests
        drive this function without touching the environment.
    discover_plugins
        When ``True`` (default) call :meth:`PluginLoader.discover` so
        the entry-point scan happens at boot. Tests pass ``False`` and
        register fakes manually via ``composition.loader.register``.
    """
    settings = settings or WorkerSettings()

    loader = PluginLoader()
    if discover_plugins:
        loader.discover()

    secret_resolver = _build_secret_resolver(settings)
    source, sink, child_dispatcher, in_memory = _build_source_and_sink(settings)
    # ``secrets=None`` is fine — Executor falls back to InMemorySecretResolver.
    # A-P0 caps are always wired from settings so the :execute path is bounded
    # in every deployment, not just when Vault is configured. A-P5: the child
    # dispatcher lets a multi-partition plan fan out one child run per partition.
    executor = Executor(
        secrets=secret_resolver,
        max_result_records=settings.max_result_records,
        max_result_bytes=settings.max_result_bytes,
        child_dispatcher=child_dispatcher,
    )

    worker = Worker(loader=loader, executor=executor, source=source, sink=sink)

    return Composition(
        settings=settings,
        loader=loader,
        executor=executor,
        source=source,
        sink=sink,
        child_dispatcher=child_dispatcher,
        worker=worker,
        in_memory=in_memory,
    )


__all__ = ["Composition", "build_composition"]

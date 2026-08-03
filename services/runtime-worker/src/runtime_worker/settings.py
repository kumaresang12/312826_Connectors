"""Worker settings loaded from environment variables.

Kept in a dedicated module so downstream tests can construct a settings
object without importing the whole worker stack. Environment variables
use the ``CF_WORKER_`` prefix to avoid clashes with the control-plane
API (``CF_CONTROL_``) and northbound (``CF_NORTHBOUND_``) prefixes.
"""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class WorkerSettings(BaseSettings):
    """Runtime worker configuration.

    Slice 2.3 exposes only the knobs the in-process worker actually
    reads. Slices 2.4\u20132.6 add Kafka bootstrap, Vault, and checkpoint
    database URLs.
    """

    model_config = SettingsConfigDict(
        env_prefix="CF_WORKER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Human-readable node id \u2014 shows up in logs and (later) the
    # scheduler's worker registry.
    node_id: str = Field(default="worker-local", max_length=64)

    # Maximum concurrent runs one worker handles. Slice 2.3 processes
    # runs sequentially; the field is here so config stays stable
    # across slices.
    max_concurrent_runs: int = Field(default=1, ge=1, le=64)

    # Bounded queue for retry re-enqueue when the scheduler is not
    # available (Slice 2.4 will remove this).
    local_retry_queue_size: int = Field(default=256, ge=0)

    # -----------------------------------------------------------------
    # A-P0 (production hardening) — bounded buffering on the :execute
    # path. The executor materialises every emitted record before
    # publishing a single RunResult, which is safe only for bounded
    # reads. These caps fail a run loudly (terminal error, with a
    # "route through the streaming ingestion path" message) before it
    # can OOM the worker or exceed the Kafka message limit. Tune per
    # deployment; the defaults are generous for bounded tool reads.
    # -----------------------------------------------------------------
    max_result_records: int = Field(
        default=100_000,
        ge=1,
        description=(
            "Max records the :execute path will buffer before failing the run "
            "as terminal. Bulk/streaming output must use the ingestion path."
        ),
    )
    max_result_bytes: int = Field(
        default=4 * 1024 * 1024,
        ge=1024,
        description=(
            "Approximate max buffered result size (bytes) before the :execute "
            "path fails the run as terminal. Guards the Kafka message limit."
        ),
    )

    # -----------------------------------------------------------------
    # Kafka backbone (Slice 2.4). All optional — when
    # ``kafka_bootstrap_servers`` is empty, the worker falls back to
    # its ``InMemoryBus`` (useful for local dev and unit tests).
    # -----------------------------------------------------------------
    kafka_bootstrap_servers: str = Field(
        default="",
        description=(
            "Comma-separated Kafka broker list (e.g. 'kafka-0:9092,kafka-1:9092'). "
            "Empty string disables the Kafka backbone."
        ),
    )
    kafka_group_id: str = Field(
        default="cf-runtime-worker",
        min_length=1,
        max_length=128,
        description="Kafka consumer group id shared by workers of the same fleet.",
    )
    kafka_connectors: Annotated[tuple[str, ...], NoDecode] = Field(
        default=(),
        description=(
            "Connectors this worker hosts. The KafkaSource subscribes to "
            "``cf.runs.{connector}`` for each name."
        ),
    )

    @field_validator("kafka_connectors", mode="before")
    @classmethod
    def _split_kafka_connectors(cls, value: object) -> object:
        """Accept a comma-separated env string in place of a JSON list.

        The field is annotated with ``NoDecode`` so pydantic-settings
        hands us the raw env string instead of first attempting
        ``json.loads``. That lets us support the shapes operators
        actually write in docker-compose / helm values files:

        * ``""``                        → ``()``   (var declared but blank)
        * ``"postgres_cdc, s3"``        → ``("postgres_cdc", "s3")``
        * ``'["postgres_cdc","s3"]'``   → ``("postgres_cdc", "s3")`` (JSON)
        * an already-parsed list/tuple  → unchanged
        """

        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if stripped == "":
            return ()
        if stripped.startswith("["):
            # Explicit JSON list — parse it ourselves since NoDecode
            # disabled the source-level decode.
            return tuple(json.loads(stripped))
        return tuple(
            part.strip() for part in stripped.split(",") if part.strip()
        )

    # -----------------------------------------------------------------
    # Phase 7 — pluggable event-bus backbone.
    # ``bus_backend`` picks which cf_bus.Bus implementation the worker
    # constructs. ``kafka`` preserves the Phase 2 default; ``nats``
    # opts the deployment into JetStream per the requirements doc.
    # -----------------------------------------------------------------
    bus_backend: str = Field(
        default="kafka",
        pattern=r"^(memory|kafka|nats)$",
        description="Which cf_bus backend to use: memory | kafka | nats.",
    )
    nats_servers: str = Field(
        default="",
        description=(
            "Comma-separated NATS server URLs (e.g. 'nats://nats-0:4222'). "
            "Only consulted when bus_backend == 'nats'."
        ),
    )

    # -----------------------------------------------------------------
    # Phase 10 — auth-broker configuration.
    # ``vault_broker_url`` empty ⇒ the worker uses ``InMemoryAuthBroker``
    # for the run (local dev, unit tests). Setting the URL opts the
    # deployment into the real ``VaultAuthBroker``; the token comes from
    # a SPIFFE-JWT-SVID exchange in production but is a static token
    # here for now.
    # -----------------------------------------------------------------
    vault_broker_url: str = Field(
        default="",
        description=(
            "Vault base URL for the auth broker. Empty disables the "
            "Vault broker and falls back to InMemoryAuthBroker."
        ),
    )
    vault_broker_token: str = Field(
        default="",
        description=(
            "Static Vault token used by StaticTokenProvider. Production "
            "deployments should replace this with a SPIFFE-backed "
            "TokenProvider at wire-up time."
        ),
    )
    vault_broker_skew_seconds: int = Field(
        default=30,
        ge=0,
        le=600,
        description=(
            "Seconds subtracted from every credential's expires_at so "
            "the runtime renews before the actual expiry."
        ),
    )


__all__ = ["WorkerSettings"]
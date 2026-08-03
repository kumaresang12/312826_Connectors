"""Scheduler settings loaded from environment variables.

Environment prefix: ``CF_SCHEDULER_`` \u2014 kept distinct from the
control-plane (``CF_CONTROL_``) and worker (``CF_WORKER_``) prefixes
so operators can tune each plane independently.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SchedulerSettings(BaseSettings):
    """Runtime scheduler configuration."""

    model_config = SettingsConfigDict(
        env_prefix="CF_SCHEDULER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Default token-bucket parameters. Per-(tenant, connector) overrides
    # will come from the policy plane in a future slice.
    default_capacity: float = Field(default=10.0, gt=0)
    default_refill_rate: float = Field(default=5.0, gt=0)

    # Rate-limit store backend. Currently only ``memory`` is wired;
    # ``redis`` will land alongside the ``[redis]`` extra.
    bucket_backend: str = Field(default="memory", pattern=r"^(memory|redis)$")

    # Redis URL, only consulted when ``bucket_backend == "redis"``.
    redis_url: str = Field(default="")

    # -----------------------------------------------------------------
    # Phase 7 — pluggable event-bus backbone. Mirrors WorkerSettings so
    # the scheduler and worker publish/consume via the same backend at
    # any given deployment.
    # -----------------------------------------------------------------
    bus_backend: str = Field(
        default="kafka",
        pattern=r"^(memory|kafka|nats)$",
        description="Which cf_bus backend to use: memory | kafka | nats.",
    )
    kafka_bootstrap_servers: str = Field(default="")
    nats_servers: str = Field(default="")


__all__ = ["SchedulerSettings"]


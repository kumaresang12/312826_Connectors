"""Runtime configuration for northbound-events.

Kept minimal — the bus/consumer choice is a construction-time decision
made in ``app.py`` from these env-driven values.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings for the events plane."""

    model_config = SettingsConfigDict(
        env_prefix="CF_EVENTS_",
        env_file=None,
        extra="ignore",
    )

    # When unset, the app wires an ``InMemoryEventBus`` — good for tests
    # and single-node dev, and keeps ``aiokafka`` optional.
    kafka_bootstrap_servers: str | None = Field(default=None)

    # Bounded so the seen-store can't grow unbounded in-process.
    seen_store_capacity: int = Field(default=100_000, gt=0)

    # The results bridge turns runtime run outcomes (cf.results.* and
    # cf.dlq.*) into tenant-facing events. Without it the event plane
    # only ever carries *inbound* vendor events, and a tenant's webhook
    # subscription stays silent when their own runs complete. Needs a
    # broker, so it is inert on the in-memory path regardless.
    results_bridge_enabled: bool = Field(default=True)

    # Consumer group for the bridge. All replicas share it so each run
    # outcome becomes exactly one event.
    results_group_id: str = Field(default="cf-events-results-bridge", min_length=1)


__all__ = ["Settings"]

"""Runtime configuration for southbound-events.

Kept env-driven and flat; the source/seen-store choice is a
construction-time decision made in ``app.py`` from these values.
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings for the inbound events plane."""

    model_config = SettingsConfigDict(
        env_prefix="CF_SOUTHBOUND_",
        env_file=None,
        extra="ignore",
    )

    # Which tenant connection the drained queue belongs to. One queue per
    # connection: the events carry no trustworthy tenant marker of their
    # own, so attribution comes from the queue we were pointed at, not
    # from anything the payload claims.
    tenant: str = Field(default="")
    connection_id: str = Field(default="")

    # When unset, the app wires an ``InMemoryEventSource`` — good for
    # tests and single-node dev, and keeps ``boto3`` optional.
    queue_url: str | None = Field(default=None)
    aws_region: str = Field(default="eu-west-2")
    #: Role in the client's account the platform assumes to read the
    #: queue. Empty ⇒ use the ambient credential chain.
    role_arn: str | None = Field(default=None)
    wait_seconds: int = Field(default=20, ge=0, le=20)

    # When unset, dedup is in-process only and does not survive restart.
    database_url: str | None = Field(default=None)
    seen_store_capacity: int = Field(default=100_000, gt=0)
    #: How long a dedup key stays honoured. Must exceed the longest
    #: plausible redelivery, including a manual DLQ replay.
    seen_retention_days: int = Field(default=14, gt=0)

    # When unset, envelopes are recorded in memory instead of published —
    # dev only. Points at the northbound-events service so inbound events
    # land on the same tenant topic as outbound ones.
    publish_base_url: str | None = Field(default=None)

    max_messages: int = Field(default=10, gt=0, le=10)
    #: Seconds to wait after an empty poll. Only used when the source
    #: does not long-poll for us.
    idle_sleep_seconds: float = Field(default=1.0, ge=0)


__all__ = ["Settings"]

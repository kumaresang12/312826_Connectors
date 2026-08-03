"""Runtime configuration for northbound-webhooks."""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven settings for the webhook plane."""

    model_config = SettingsConfigDict(
        env_prefix="CF_WEBHOOKS_",
        env_file=None,
        extra="ignore",
    )

    # Durable subscription store (B.M2). When set, the service backs
    # subscriptions (and their HMAC secrets) with SQL so they survive a
    # restart; unset/empty falls back to the in-memory store. The value
    # is a SQLAlchemy async URL, e.g.
    # ``postgresql+asyncpg://cf:cf@postgres:5432/cf``.
    database_url: str | None = Field(default=None)

    # Bus the delivery consumer drains. Unset means the service runs as
    # an admin API only: subscriptions can be managed but nothing will
    # ever fire, because there is no cross-process bus to read from.
    kafka_bootstrap_servers: str | None = Field(default=None)

    @field_validator("database_url", "kafka_bootstrap_servers", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        # Compose passes an empty string as the "in-memory" escape hatch;
        # treat "" the same as unset so callers only check ``is None``.
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    # Retry ceiling. After this many failed HTTP attempts a delivery
    # goes to the DLQ.
    max_attempts: int = Field(default=6, ge=1, le=20)

    # Base delay for exponential backoff (seconds). Attempt ``n``
    # waits ``base * 2**(n-1)`` plus up to ``base`` seconds of jitter,
    # capped at ``backoff_max_seconds``.
    backoff_base_seconds: float = Field(default=1.0, gt=0.0)
    backoff_max_seconds: float = Field(default=60.0, gt=0.0)

    # HTTP timeout per attempt. Kept small so a hung subscriber
    # doesn't starve the worker's concurrency budget.
    request_timeout_seconds: float = Field(default=10.0, gt=0.0)

    # DLQ bound.
    dead_letter_capacity: int = Field(default=10_000, gt=0)

    # Kafka consumer group for the delivery loop. Every replica shares
    # it, so each envelope is delivered by exactly one of them.
    delivery_group_id: str = Field(default="cf-webhook-delivery", min_length=1)

    # Cross-restart dedup bound for the delivery consumer.
    seen_store_capacity: int = Field(default=100_000, gt=0)


__all__ = ["Settings"]

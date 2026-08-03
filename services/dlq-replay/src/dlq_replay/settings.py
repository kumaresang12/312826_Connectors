"""Runtime settings for dlq-replay."""

from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CF_DLQ_", extra="ignore")

    # Ring-buffer capacity for the in-memory store. Zero disables the
    # bound (unsafe in production, fine for tests). Ignored when the SQL
    # backend is active — that store is intentionally unbounded so
    # poison payloads are retained for audit instead of being evicted.
    store_capacity: int = 10_000

    # How many discarded entries to retain before dropping them.
    discard_retention: int = 1_000

    # Durable DLQ store (B.M3). When set, dead-lettered records (and
    # their replay/discard state) are backed by SQL so they survive a
    # restart and are never silently evicted; unset/empty falls back to
    # the in-memory LRU. Value is a SQLAlchemy async URL, e.g.
    # ``postgresql+asyncpg://cf:cf@postgres:5432/cf``.
    database_url: str | None = None

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        # Compose passes an empty string as the "in-memory" escape hatch;
        # treat "" the same as unset so callers only check ``is None``.
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

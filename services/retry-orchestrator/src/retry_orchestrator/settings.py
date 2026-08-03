"""Runtime settings for retry-orchestrator (``CF_RETRY_*``)."""

from __future__ import annotations

import re

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SPLIT = re.compile(r"[,\s]+")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CF_RETRY_", extra="ignore")

    # Loop-only service (no HTTP surface — same shape as runtime-worker).
    log_level: str = "info"

    # Kafka broker. Empty ⇒ in-memory adapters (dev / ``--check`` / tests).
    kafka_bootstrap_servers: str = ""
    # Connectors this instance covers. It subscribes to
    # ``cf.runs.{c}`` and ``cf.results.{c}`` for each. Comma/space list.
    connectors: str = ""
    # Consumer-group prefix. Runs and results get distinct groups derived
    # from this so the orchestrator reads its own copy of each topic
    # (never stealing from the worker or the control-plane consumer).
    group_prefix: str = "cf-retry-orchestrator"

    # Durable side-store. When set, dispatched requests + pending retries
    # survive a restart (so a scheduled retry still fires). Empty/unset ⇒
    # in-memory store (fine for tests; loses pending retries on restart).
    database_url: str | None = None

    # Retry policy.
    max_attempts: int = 5
    base_delay_seconds: float = 1.0
    max_delay_seconds: float = 60.0

    # Due-retry drain cadence + batch size.
    poll_interval_seconds: float = 2.0
    claim_batch: int = 100

    # Dispatched rows whose result never arrived (e.g. the run completed
    # while the orchestrator was down) are swept after this TTL so the
    # side-store does not grow without bound.
    orphan_ttl_seconds: float = 86_400.0

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        # Compose passes "" as the in-memory escape hatch; treat it as unset
        # so callers only check ``is None``.
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @property
    def connector_names(self) -> tuple[str, ...]:
        """Parsed, de-duplicated connector list preserving first-seen order."""
        seen: dict[str, None] = {}
        for raw in _SPLIT.split(self.connectors.strip()):
            name = raw.strip()
            if name:
                seen.setdefault(name, None)
        return tuple(seen)

    @property
    def runs_group_id(self) -> str:
        return f"{self.group_prefix}-runs"

    @property
    def results_group_id(self) -> str:
        return f"{self.group_prefix}-results"


__all__ = ["Settings"]

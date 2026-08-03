"""Composition root for the northbound-rest process.

Wires the ASGI app defined by :func:`northbound_rest.app.create_app`
against:

* an :class:`InMemoryConnectionResolver` seeded from an optional JSON
  file (``CF_NR_CONNECTIONS_FILE``) so a local operator can drop in
  a few connections without booting the control plane;
* a co-located, in-process :class:`SchedulerService` — the same
  composition the scheduler process uses when its bus backend is
  ``memory``. This gives northbound-rest an end-to-end path (dispatch
  → rate limit → accept) without an out-of-process scheduler; the
  ``[kafka]`` deployment swaps ``accept`` for a Kafka producer via
  the scheduler composition;
* an :class:`InMemoryRunRegistry` for idempotency-replay bookkeeping.

Read from a tiny local :class:`Settings` (``CF_NR_`` env prefix) so
the northbound service stays independent of the scheduler's env vars.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from scheduler.composition import build_composition as build_scheduler
from scheduler.service import SchedulerService

from northbound_rest.dispatcher import (
    Dispatcher,
    InMemoryConnectionResolver,
    MutableConnectionResolver,
    ResolvedConnection,
)
from northbound_rest.registry import InMemoryRunRegistry, RunRegistry

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.ext.asyncio import AsyncEngine

log = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Northbound-REST composition-root settings."""

    model_config = SettingsConfigDict(
        env_prefix="CF_NR_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    #: Optional path to a JSON file of connections to seed the resolver
    #: with. Format: ``{"<connection_id>": {"tenant": "...", "connector":
    #: "...", "connector_version": "1.0.0", "config_values": {...},
    #: "secret_refs": {"password": "vault://..."}}, ...}``.
    connections_file: str = Field(default="")

    #: When set, connections are persisted to SQL (Postgres in prod,
    #: aiosqlite in dev) so a console-created connection survives a
    #: restart without a JSON-file edit. Empty / unset falls back to the
    #: ephemeral in-memory resolver. The JSON file above is still honored
    #: as a *seed* — read through into an empty SQL store on boot.
    database_url: str | None = Field(default=None)

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v


@dataclass(frozen=True, slots=True)
class Composition:
    """Live objects backing a northbound-rest process."""

    settings: Settings
    resolver: MutableConnectionResolver
    scheduler: SchedulerService
    registry: RunRegistry
    dispatcher: Dispatcher
    #: Present only when the SQL backend is active; disposed by the app
    #: lifespan on shutdown.
    engine: AsyncEngine | None = None


def _load_connections(path: str) -> dict[str, ResolvedConnection]:
    if not path:
        return {}
    p = Path(path)
    if not p.is_file():
        log.warning(
            "CF_NR_CONNECTIONS_FILE=%s does not exist; starting with an "
            "empty connections registry",
            path,
        )
        return {}
    raw: Any = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(
            f"{path!r}: expected a JSON object mapping connection_id -> spec"
        )
    out: dict[str, ResolvedConnection] = {}
    for cid, spec in raw.items():
        if not isinstance(spec, dict):
            raise ValueError(f"{path!r}: connection {cid!r} spec must be an object")
        try:
            out[cid] = ResolvedConnection(
                tenant=spec["tenant"],
                connector=spec["connector"],
                connector_version=spec["connector_version"],
                config_values=dict(spec.get("config_values", {})),
                secret_refs=dict(spec.get("secret_refs", {})),
            )
        except KeyError as exc:
            raise ValueError(
                f"{path!r}: connection {cid!r} missing required field {exc.args[0]!r}"
            ) from exc
    return out


async def _seed_if_empty(
    resolver: MutableConnectionResolver,
    seed: dict[str, ResolvedConnection],
) -> None:
    """Read the JSON-file connections through into an empty SQL store.

    Only seeds when the store is empty so operator edits made via the
    ``/v1/connections`` API are never clobbered by a stale file on the
    next boot.
    """

    if not seed:
        return
    if not await resolver.is_empty():
        return
    for cid, conn in seed.items():
        await resolver.create(cid, conn)
    log.info("seeded %d connection(s) from CF_NR_CONNECTIONS_FILE", len(seed))


def _build_sql_resolver(
    database_url: str,
    seed: dict[str, ResolvedConnection],
) -> tuple[MutableConnectionResolver, AsyncEngine]:
    # Imported lazily so the in-memory path never needs the ``[sql]`` extra.
    from northbound_rest.db.session import build_engine
    from northbound_rest.db.store import SQLAlchemyConnectionResolver

    engine = build_engine(database_url)
    resolver = SQLAlchemyConnectionResolver(engine)
    asyncio.run(_seed_if_empty(resolver, seed))
    return resolver, engine


def build_composition(settings: Settings | None = None) -> Composition:
    """Assemble the northbound-rest composition."""
    settings = settings or Settings()

    seed = _load_connections(settings.connections_file)
    resolver: MutableConnectionResolver
    engine: AsyncEngine | None
    if settings.database_url:
        resolver, engine = _build_sql_resolver(settings.database_url, seed)
    else:
        resolver = InMemoryConnectionResolver(seed)
        engine = None

    # Co-locate the scheduler. In the compose stack there is *also* a
    # standalone scheduler process reachable over HTTP; a future
    # refactor swaps this in-process instance for an HTTP client without
    # touching Dispatcher. For now the in-process path keeps
    # northbound-rest end-to-end usable on a single node.
    scheduler_comp = build_scheduler()
    registry: RunRegistry = InMemoryRunRegistry()
    dispatcher = Dispatcher(
        resolver=resolver,
        scheduler=scheduler_comp.service,
        registry=registry,
    )

    return Composition(
        settings=settings,
        resolver=resolver,
        scheduler=scheduler_comp.service,
        registry=registry,
        dispatcher=dispatcher,
        engine=engine,
    )


__all__ = ["Composition", "Settings", "build_composition"]

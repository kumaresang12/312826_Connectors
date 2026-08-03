"""SQL-backed seen-store.

Implements the same :class:`southbound_events.dedup.SeenStore` Protocol
as ``InMemorySeenStore``, so the intake loop is backend-agnostic. Two
differences from the in-memory store, both of them the reason this
exists:

- **It survives a restart.** An LRU forgets every key when the process
  dies, so a redelivery straight after a deploy is indistinguishable from
  a first delivery.
- **It is not evicted by capacity.** Rows leave only when
  :meth:`SqlSeenStore.prune` retires them past the retention window, so a
  busy tenant cannot push another tenant's keys out and reopen a
  duplicate window.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from southbound_events.db.models import Base, SeenEventRow
from southbound_events.db.session import (
    build_engine,
    build_sessionmaker,
    session_scope,
)


def _tenant_of(key: str) -> str:
    """The tenant prefix ``dedup_key`` put on the front of the key."""
    return key.split(":", 1)[0] if ":" in key else ""


class SqlSeenStore:
    """Async, SQL-backed, restart-durable implementation of ``SeenStore``."""

    __slots__ = ("_sessionmaker",)

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def seen(self, key: str) -> bool:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(SeenEventRow, key)
            return row is not None

    async def remember(self, key: str) -> None:
        """Record ``key``. Safe to call twice, and safe under a race.

        Two workers can be handed the same redelivered message at once.
        Rather than check-then-insert (which has a window between the two
        halves), this lets the primary key arbitrate and treats the
        losing insert as success — the key is recorded either way, which
        is all the caller asked for.
        """
        try:
            async with session_scope(self._sessionmaker) as session:
                session.add(
                    SeenEventRow(
                        key=key,
                        tenant=_tenant_of(key),
                        first_seen_at=datetime.now(UTC),
                    )
                )
        except IntegrityError:
            return

    async def prune(self, *, older_than: datetime) -> int:
        """Delete keys first seen before ``older_than``; returns the count.

        Retention has to outlast the longest plausible redelivery, not
        just the visibility timeout: an event parked in a DLQ and replayed
        by hand days later should still be recognised as a duplicate.
        """
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(
                delete(SeenEventRow).where(SeenEventRow.first_seen_at < older_than)
            )
            # ``execute`` is typed as returning ``Result``, but a DML
            # statement always yields a ``CursorResult``, which is where
            # ``rowcount`` lives.
            return int(cast("CursorResult[Any]", result).rowcount or 0)

    async def size(self) -> int:
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(select(func.count()).select_from(SeenEventRow))
            return int(result.scalar_one())


async def create_all(engine: AsyncEngine) -> None:
    """Create the table directly, for tests and single-node dev.

    Production goes through Alembic; this is the escape hatch that keeps
    a SQLite-backed test from needing a migration run.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


def build_sql_store(database_url: str) -> tuple[SqlSeenStore, AsyncEngine]:
    """Build a SQL seen-store (and its engine) from a database URL.

    The engine is returned so the caller can dispose it on shutdown.
    Engine construction does not open a connection, so this is safe at
    boot time before the database is reachable.
    """
    engine = build_engine(database_url)
    return SqlSeenStore(build_sessionmaker(engine)), engine


__all__ = ["SqlSeenStore", "build_sql_store", "create_all"]

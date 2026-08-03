"""SQL-backed DLQ store.

Implements the same :class:`dlq_replay.store.DLQStore` Protocol as
``InMemoryDLQStore`` so the Kafka consumer and the admin surface are
backend-agnostic. Two behavioural differences from the in-memory store,
both intentional and matching the roadmap (B.M3):

- **Unbounded.** No capacity eviction — the whole point of the SQL
  backend is that poison payloads are retained for audit/compliance
  instead of being silently dropped by an LRU.
- **``put`` on a duplicate id** refreshes ``request`` / ``result`` while
  preserving ``received_at`` and lifecycle fields, exactly like the
  in-memory store (idempotent re-ingest under at-least-once delivery).
"""

from __future__ import annotations

from datetime import UTC, datetime

from runtime_worker import RunRequest, RunResult
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from dlq_replay.db.models import DlqItemRow
from dlq_replay.db.session import (
    build_engine,
    build_sessionmaker,
    session_scope,
)
from dlq_replay.models import DLQEntry, DLQStatus


def _utc(value: datetime | None) -> datetime | None:
    """Re-attach UTC to a naive timestamp (SQLite drops tzinfo on write)."""

    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _to_record(row: DlqItemRow) -> DLQEntry:
    return DLQEntry(
        id=row.id,
        tenant=row.tenant,
        connector=row.connector,
        capability=row.capability,
        request=RunRequest.model_validate(row.request),
        result=RunResult.model_validate(row.result),
        received_at=_utc(row.received_at),  # type: ignore[arg-type]
        status=DLQStatus(row.status),
        replayed_at=_utc(row.replayed_at),
        replay_run_id=row.replay_run_id,
        replay_count=row.replay_count,
        discarded_at=_utc(row.discarded_at),
        discard_reason=row.discard_reason,
        dlp_action=row.dlp_action,
        dlp_data_classes=tuple(row.dlp_data_classes or ()),
    )


def _to_row(entry: DLQEntry) -> DlqItemRow:
    return DlqItemRow(
        id=entry.id,
        tenant=entry.tenant,
        connector=entry.connector,
        capability=entry.capability,
        request=entry.request.model_dump(mode="json"),
        result=entry.result.model_dump(mode="json"),
        received_at=entry.received_at,
        status=entry.status.value,
        replayed_at=entry.replayed_at,
        replay_run_id=entry.replay_run_id,
        replay_count=entry.replay_count,
        discarded_at=entry.discarded_at,
        discard_reason=entry.discard_reason,
        dlp_action=entry.dlp_action,
        dlp_data_classes=list(entry.dlp_data_classes),
    )


class SQLAlchemyDlqStore:
    """Async, SQL-backed, unbounded implementation of ``DLQStore``."""

    __slots__ = ("_sessionmaker",)

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def put(self, entry: DLQEntry) -> None:
        async with session_scope(self._sessionmaker) as session:
            existing = await session.get(DlqItemRow, entry.id)
            if existing is not None:
                # Duplicate delivery: keep original received_at + lifecycle;
                # only refresh the payload (attempt count may be higher).
                existing.request = entry.request.model_dump(mode="json")
                existing.result = entry.result.model_dump(mode="json")
                return
            session.add(_to_row(entry))

    async def get(self, entry_id: str) -> DLQEntry | None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(DlqItemRow, entry_id)
            return _to_record(row) if row is not None else None

    async def list(
        self,
        *,
        tenant: str | None = None,
        connector: str | None = None,
        status: DLQStatus | None = None,
        limit: int = 100,
    ) -> list[DLQEntry]:
        if limit <= 0:
            return []
        stmt = select(DlqItemRow)
        if tenant is not None:
            stmt = stmt.where(DlqItemRow.tenant == tenant)
        if connector is not None:
            stmt = stmt.where(DlqItemRow.connector == connector)
        if status is not None:
            stmt = stmt.where(DlqItemRow.status == status.value)
        # received_at approximates insertion order (set at ingest); id is
        # the stable tiebreaker so pagination is deterministic.
        stmt = stmt.order_by(DlqItemRow.received_at, DlqItemRow.id).limit(limit)
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_record(r) for r in rows]

    async def update(self, entry: DLQEntry) -> None:
        # Full replace by pk (the caller mutated a fetched entry). merge
        # upserts, matching the in-memory store's ``_entries[id] = entry``.
        async with session_scope(self._sessionmaker) as session:
            await session.merge(_to_row(entry))

    async def size(self) -> int:
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(select(func.count()).select_from(DlqItemRow))
            return int(result.scalar_one())


def build_sql_store(database_url: str) -> tuple[SQLAlchemyDlqStore, AsyncEngine]:
    """Build a SQL store (and its engine) from a database URL.

    The engine is returned so the caller can dispose it on shutdown.
    Engine construction does not open a connection, so this is safe at
    boot time before the database is reachable.
    """

    engine = build_engine(database_url)
    return SQLAlchemyDlqStore(build_sessionmaker(engine)), engine


__all__ = ["SQLAlchemyDlqStore", "build_sql_store"]

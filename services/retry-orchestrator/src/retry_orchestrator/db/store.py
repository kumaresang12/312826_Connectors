"""SQL-backed :class:`~retry_orchestrator.store.RetryStore`.

Same Protocol as ``InMemoryRetryStore`` so the orchestrator is
backend-agnostic. Durable by design: dispatched requests and pending
retries survive a restart, so a scheduled retry still fires after the
orchestrator (or the whole stack) bounces — an in-memory ``asyncio.sleep``
would forget it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from runtime_worker import RunRequest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from retry_orchestrator.db.models import RetryRunRow
from retry_orchestrator.db.session import (
    build_engine,
    build_sessionmaker,
    session_scope,
)
from retry_orchestrator.store import (
    STATUS_DISPATCHED,
    STATUS_RETRY_PENDING,
    PendingRun,
)


def _utc(value: datetime | None) -> datetime | None:
    """Re-attach UTC to a naive timestamp (SQLite drops tzinfo on write)."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _to_record(row: RetryRunRow) -> PendingRun:
    return PendingRun(
        run_id=row.run_id,
        tenant=row.tenant,
        connector=row.connector,
        capability=row.capability,
        request=RunRequest.model_validate(row.request),
        attempt=row.attempt,
        status=row.status,
        created_at=_utc(row.created_at),  # type: ignore[arg-type]
        updated_at=_utc(row.updated_at),  # type: ignore[arg-type]
        next_attempt_at=_utc(row.next_attempt_at),
        last_error_type=row.last_error_type,
        last_error_message=row.last_error_message,
    )


class SQLAlchemyRetryStore:
    """Async, SQL-backed implementation of ``RetryStore``."""

    __slots__ = ("_sessionmaker",)

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def remember(self, request: RunRequest) -> None:
        now = _utcnow()
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(RetryRunRow, request.run_id)
            if row is not None:
                row.request = request.model_dump(mode="json")
                row.attempt = max(row.attempt, request.attempt)
                row.status = STATUS_DISPATCHED
                row.next_attempt_at = None
                row.updated_at = now
                return
            session.add(
                RetryRunRow(
                    run_id=request.run_id,
                    tenant=request.tenant,
                    connector=request.connector,
                    capability=request.capability,
                    request=request.model_dump(mode="json"),
                    attempt=request.attempt,
                    status=STATUS_DISPATCHED,
                    next_attempt_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )

    async def get(self, run_id: str) -> PendingRun | None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(RetryRunRow, run_id)
            return _to_record(row) if row is not None else None

    async def schedule_retry(
        self,
        run_id: str,
        *,
        request: RunRequest,
        attempt: int,
        next_attempt_at: datetime,
        error_type: str | None,
        error_message: str | None,
    ) -> None:
        now = _utcnow()
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(RetryRunRow, run_id)
            if row is None:
                row = RetryRunRow(
                    run_id=run_id,
                    tenant=request.tenant,
                    connector=request.connector,
                    capability=request.capability,
                    created_at=now,
                )
                session.add(row)
            row.request = request.model_dump(mode="json")
            row.attempt = attempt
            row.status = STATUS_RETRY_PENDING
            row.next_attempt_at = next_attempt_at
            row.last_error_type = error_type
            row.last_error_message = error_message
            row.updated_at = now

    async def forget(self, run_id: str) -> None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(RetryRunRow, run_id)
            if row is not None:
                await session.delete(row)

    async def claim_due(self, now: datetime, limit: int) -> list[PendingRun]:
        if limit <= 0:
            return []
        stmt = (
            select(RetryRunRow)
            .where(RetryRunRow.status == STATUS_RETRY_PENDING)
            .where(RetryRunRow.next_attempt_at.is_not(None))
            .where(RetryRunRow.next_attempt_at <= now)
            .order_by(RetryRunRow.next_attempt_at, RetryRunRow.run_id)
            .limit(limit)
        )
        async with session_scope(self._sessionmaker) as session:
            rows = list((await session.execute(stmt)).scalars().all())
            claimed = [_to_record(r) for r in rows]
            # Flip claimed rows to dispatched in the same transaction so a
            # concurrent poll / re-delivered result cannot double-publish.
            for row in rows:
                row.status = STATUS_DISPATCHED
                row.next_attempt_at = None
                row.updated_at = now
            return claimed

    async def sweep_orphans(self, older_than: datetime) -> int:
        stmt = (
            select(RetryRunRow)
            .where(RetryRunRow.status == STATUS_DISPATCHED)
            .where(RetryRunRow.updated_at < older_than)
        )
        async with session_scope(self._sessionmaker) as session:
            rows = list((await session.execute(stmt)).scalars().all())
            for row in rows:
                await session.delete(row)
            return len(rows)

    async def size(self) -> int:
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(select(func.count()).select_from(RetryRunRow))
            return int(result.scalar_one())


def build_sql_store(database_url: str) -> tuple[SQLAlchemyRetryStore, AsyncEngine]:
    """Build a SQL store (and its engine) from a database URL.

    The engine is returned so the caller can dispose it on shutdown.
    Engine construction does not open a connection, so this is safe at boot
    before the database is reachable.
    """
    engine = build_engine(database_url)
    return SQLAlchemyRetryStore(build_sessionmaker(engine)), engine


__all__ = ["SQLAlchemyRetryStore", "build_sql_store"]

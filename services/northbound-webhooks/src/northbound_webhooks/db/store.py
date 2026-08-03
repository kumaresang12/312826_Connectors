"""SQL-backed subscription store.

Implements the same :class:`northbound_webhooks.store.SubscriptionStore`
Protocol as ``InMemorySubscriptionStore`` so the admin surface and the
delivery worker are backend-agnostic. Behavioural parity is the
contract:

- ``add`` raises ``ValueError`` on a duplicate id (the admin route maps
  that to a 409), matching the in-memory store.
- ``matching`` returns only *active* subscriptions whose tenant matches
  and whose (nullable) connector/capability wildcards line up — the
  exact predicate from :meth:`Subscription.matches`, pushed into SQL.
- ``delete`` is idempotent (``False`` when the row was already gone).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from northbound_webhooks.db.models import SubscriptionRow
from northbound_webhooks.db.session import (
    build_engine,
    build_sessionmaker,
    session_scope,
)
from northbound_webhooks.models import Subscription


def _utc(value: datetime) -> datetime:
    """Re-attach UTC to a naive timestamp (SQLite drops tzinfo on write)."""

    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _to_record(row: SubscriptionRow) -> Subscription:
    return Subscription(
        id=row.id,
        tenant_id=row.tenant_id,
        url=row.url,  # type: ignore[arg-type]  # pydantic coerces str -> HttpUrl
        connector=row.connector,
        capability=row.capability,
        secret=row.secret_ciphertext,
        created_at=_utc(row.created_at),
        active=row.active,
    )


def _to_row(sub: Subscription) -> SubscriptionRow:
    return SubscriptionRow(
        id=sub.id,
        tenant_id=sub.tenant_id,
        url=str(sub.url),
        connector=sub.connector,
        capability=sub.capability,
        secret_ciphertext=sub.secret,
        active=sub.active,
        created_at=sub.created_at,
    )


class SQLAlchemySubscriptionStore:
    """Async, SQL-backed implementation of ``SubscriptionStore``."""

    __slots__ = ("_sessionmaker",)

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def add(self, subscription: Subscription) -> None:
        try:
            async with session_scope(self._sessionmaker) as session:
                session.add(_to_row(subscription))
        except IntegrityError as exc:
            # Primary-key collision on ``id`` — same surface as the
            # in-memory store so the admin route still returns 409.
            raise ValueError(
                f"subscription {subscription.id!r} already exists"
            ) from exc

    async def get(self, subscription_id: str) -> Subscription | None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(SubscriptionRow, subscription_id)
            return _to_record(row) if row is not None else None

    async def delete(self, subscription_id: str) -> bool:
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(
                sa_delete(SubscriptionRow).where(
                    SubscriptionRow.id == subscription_id
                )
            )
            return (result.rowcount or 0) > 0

    async def list_all(self) -> list[Subscription]:
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(select(SubscriptionRow))).scalars().all()
            return [_to_record(r) for r in rows]

    async def matching(
        self, *, tenant_id: str, connector: str, capability: str
    ) -> list[Subscription]:
        # Push Subscription.matches() into the WHERE clause: active only,
        # tenant must equal, and a NULL connector/capability is a wildcard.
        stmt = select(SubscriptionRow).where(
            SubscriptionRow.active.is_(True),
            SubscriptionRow.tenant_id == tenant_id,
            (SubscriptionRow.connector.is_(None))
            | (SubscriptionRow.connector == connector),
            (SubscriptionRow.capability.is_(None))
            | (SubscriptionRow.capability == capability),
        )
        async with session_scope(self._sessionmaker) as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_record(r) for r in rows]


def build_sql_store(database_url: str) -> tuple[SQLAlchemySubscriptionStore, AsyncEngine]:
    """Build a SQL store (and its engine) from a database URL.

    The engine is returned so the caller can dispose it on shutdown.
    Engine construction does not open a connection, so this is safe to
    call at import/boot time before the database is reachable.
    """

    engine = build_engine(database_url)
    return SQLAlchemySubscriptionStore(build_sessionmaker(engine)), engine


__all__ = ["SQLAlchemySubscriptionStore", "build_sql_store"]

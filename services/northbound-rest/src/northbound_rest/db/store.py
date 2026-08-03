"""SQLAlchemy-backed connection resolver.

Implements :class:`northbound_rest.dispatcher.ConnectionResolver`
(``resolve``) plus the small mutation surface the ``/v1/connections``
admin router needs (``create`` / ``delete`` / ``list_connections`` /
``is_empty``). Semantics match :class:`InMemoryConnectionResolver`:

* ``create`` is an upsert — re-registering the same ``connection_id``
  overwrites the row (the control plane's register-on-create hook is
  naturally idempotent this way).
* ``resolve`` returns ``None`` for an unknown id (never raises).
* ``delete`` returns ``False`` when the id was already absent.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete as sql_delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from northbound_rest.db.models import ConnectionRow
from northbound_rest.db.session import build_sessionmaker, session_scope
from northbound_rest.dispatcher import ResolvedConnection


def _to_resolved(row: ConnectionRow) -> ResolvedConnection:
    return ResolvedConnection(
        tenant=row.tenant,
        connector=row.connector,
        connector_version=row.connector_version,
        config_values=dict(row.config_values or {}),
        secret_refs=dict(row.secret_refs or {}),
    )


class SQLAlchemyConnectionResolver:
    """Durable connection registry backed by the ``connections`` table."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        sessionmaker: async_sessionmaker | None = None,
    ) -> None:
        self._engine = engine
        self._sessionmaker = sessionmaker or build_sessionmaker(engine)

    async def resolve(self, connection_id: str) -> ResolvedConnection | None:
        async with session_scope(self._sessionmaker) as session:
            row = await session.get(ConnectionRow, connection_id)
            if row is None:
                return None
            return _to_resolved(row)

    async def create(
        self, connection_id: str, connection: ResolvedConnection
    ) -> None:
        """Insert or overwrite the connection keyed by ``connection_id``."""

        async with session_scope(self._sessionmaker) as session:
            row = await session.get(ConnectionRow, connection_id)
            if row is None:
                session.add(
                    ConnectionRow(
                        name=connection_id,
                        tenant=connection.tenant,
                        connector=connection.connector,
                        connector_version=connection.connector_version,
                        config_values=dict(connection.config_values),
                        secret_refs=dict(connection.secret_refs),
                        created_at=datetime.now(UTC),
                    )
                )
            else:
                row.tenant = connection.tenant
                row.connector = connection.connector
                row.connector_version = connection.connector_version
                row.config_values = dict(connection.config_values)
                row.secret_refs = dict(connection.secret_refs)

    async def delete(self, connection_id: str) -> bool:
        async with session_scope(self._sessionmaker) as session:
            result = await session.execute(
                sql_delete(ConnectionRow).where(ConnectionRow.name == connection_id)
            )
            return bool(result.rowcount)

    async def list_connections(self) -> list[tuple[str, ResolvedConnection]]:
        async with session_scope(self._sessionmaker) as session:
            rows = (
                await session.execute(
                    select(ConnectionRow).order_by(ConnectionRow.created_at)
                )
            ).scalars()
            return [(row.name, _to_resolved(row)) for row in rows]

    async def is_empty(self) -> bool:
        async with session_scope(self._sessionmaker) as session:
            count = await session.scalar(select(func.count()).select_from(ConnectionRow))
            return not count


__all__ = ["SQLAlchemyConnectionResolver"]

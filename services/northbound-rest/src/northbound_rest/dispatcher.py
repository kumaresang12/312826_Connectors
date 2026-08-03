"""Dispatcher — bridges northbound HTTP into the runtime plane.

The dispatcher's job is to:

1. Resolve ``connection_id`` to ``(connector, connector_version,
   config_values, secret_refs)`` via a ``ConnectionResolver``.
2. Enforce idempotency via the ``RunRegistry``.
3. Build a ``RunRequest`` and submit it through the ``SchedulerService``.

Everything above the scheduler (rate limiting, Kafka publish, worker
execution) is handled by Phase 2 components — the northbound layer
just prepares the envelope and reads the outcome.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from runtime_worker import RunRequest
from scheduler.service import SchedulerRateLimited, SchedulerService

from northbound_rest.registry import RunRegistry, utcnow
from northbound_rest.schemas import ActionRequest, RunView


class ConnectionNotFound(Exception):
    """Raised when ``connection_id`` doesn't resolve."""


class DispatchRateLimited(Exception):
    """Wrapper around ``SchedulerRateLimited`` — carries the retry hint."""

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__("rate limited")
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class ResolvedConnection:
    """What the dispatcher needs from a connection registry."""

    tenant: str
    connector: str
    connector_version: str
    config_values: dict[str, Any]
    secret_refs: dict[str, str]


@runtime_checkable
class ConnectionResolver(Protocol):
    """Northbound-facing view of the connections registry.

    Phase 3 keeps this as a Protocol so tests can inject a dict-backed
    fake; a real implementation reads from the control plane in a
    later slice.
    """

    async def resolve(self, connection_id: str) -> ResolvedConnection | None:
        ...  # pragma: no cover - protocol


@runtime_checkable
class MutableConnectionResolver(ConnectionResolver, Protocol):
    """A resolver that can also be written to at runtime.

    Implemented by both :class:`InMemoryConnectionResolver` and
    :class:`northbound_rest.db.store.SQLAlchemyConnectionResolver`, so the
    ``/v1/connections`` admin router is backend-agnostic.
    """

    async def create(
        self, connection_id: str, connection: ResolvedConnection
    ) -> None:  # pragma: no cover - protocol
        ...

    async def delete(self, connection_id: str) -> bool:  # pragma: no cover - protocol
        ...

    async def list_connections(
        self,
    ) -> list[tuple[str, ResolvedConnection]]:  # pragma: no cover - protocol
        ...

    async def is_empty(self) -> bool:  # pragma: no cover - protocol
        ...


class InMemoryConnectionResolver:
    """Dict-backed resolver used by tests and single-node dev.

    Exposes the same mutation surface (``create`` / ``delete`` /
    ``list_connections`` / ``is_empty``) as
    :class:`northbound_rest.db.store.SQLAlchemyConnectionResolver` so the
    ``/v1/connections`` admin router works against either backend.
    """

    def __init__(self, connections: dict[str, ResolvedConnection] | None = None) -> None:
        self._connections: dict[str, ResolvedConnection] = dict(connections or {})

    def register(self, connection_id: str, connection: ResolvedConnection) -> None:
        """Synchronous seed helper (kept for existing tests/fixtures)."""
        self._connections[connection_id] = connection

    async def resolve(self, connection_id: str) -> ResolvedConnection | None:
        return self._connections.get(connection_id)

    async def create(
        self, connection_id: str, connection: ResolvedConnection
    ) -> None:
        """Upsert — matches the SQL resolver's overwrite-on-conflict."""
        self._connections[connection_id] = connection

    async def delete(self, connection_id: str) -> bool:
        return self._connections.pop(connection_id, None) is not None

    async def list_connections(self) -> list[tuple[str, ResolvedConnection]]:
        return list(self._connections.items())

    async def is_empty(self) -> bool:
        return not self._connections


class Dispatcher:
    """Wire ``ActionRequest`` -> ``RunRequest`` -> ``SchedulerService``."""

    __slots__ = ("_default_deadline", "_registry", "_resolver", "_scheduler")

    def __init__(
        self,
        *,
        resolver: ConnectionResolver,
        scheduler: SchedulerService,
        registry: RunRegistry,
        default_deadline: timedelta = timedelta(minutes=5),
    ) -> None:
        self._resolver = resolver
        self._scheduler = scheduler
        self._registry = registry
        self._default_deadline = default_deadline

    @property
    def resolver(self) -> ConnectionResolver:
        """The connection resolver, for the ``/v1/connections`` admin router."""
        return self._resolver

    async def dispatch(
        self,
        *,
        connection_id: str,
        capability: str,
        idempotency_key: str,
        principal: str,
        body: ActionRequest,
        trace_id: str | None = None,
    ) -> RunView:
        """Return a ``RunView`` for a fresh or replayed dispatch.

        Raises
        ------
        ConnectionNotFound
            When ``connection_id`` doesn't exist.
        DispatchRateLimited
            When the scheduler's token bucket is empty.
        """

        conn = await self._resolver.resolve(connection_id)
        if conn is None:
            raise ConnectionNotFound(connection_id)

        # Idempotency check: same (tenant, connection, capability, key)
        # returns the original ``RunView`` untouched.
        replay = await self._registry.lookup_idempotent(
            tenant=conn.tenant,
            connection_id=connection_id,
            capability=capability,
            key=idempotency_key,
        )
        if replay is not None:
            return replay

        now = utcnow()
        deadline = body.deadline or (now + self._default_deadline)
        # ``RunRequest.deadline`` is validated by Pydantic; ensure tz-aware.
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)

        run_id = f"run-{uuid.uuid4().hex}"
        request = RunRequest(
            run_id=run_id,
            tenant=conn.tenant,
            connector=conn.connector,
            connector_version=conn.connector_version,
            capability=capability,
            connection_id=connection_id,
            config_values=conn.config_values,
            secret_refs=conn.secret_refs,
            input=body.input,
            idempotency_key=idempotency_key,
            trace_id=trace_id or run_id,
            deadline=deadline,
            attempt=1,
            principal=principal,
        )

        view = RunView(
            run_id=run_id,
            status="pending",
            tenant=conn.tenant,
            connection_id=connection_id,
            capability=capability,
            idempotency_key=idempotency_key,
            created_at=now,
        )
        # Register BEFORE submitting so a fast worker can't finish and
        # ``update`` before ``register`` has run.
        await self._registry.register(view)

        try:
            await self._scheduler.submit(request)
        except SchedulerRateLimited as exc:
            # Roll back the registration so a retry gets a fresh handle.
            # (Registry API is minimal by design; we mutate via update
            # to a terminal state so callers polling in the meantime see
            # a failure rather than a phantom pending run.)
            failed = view.model_copy(
                update={
                    "status": "failed",
                    "error_type": "RateLimitedError",
                    "error_message": str(exc),
                    "finished_at": datetime.now(UTC),
                },
            )
            await self._registry.update(failed)
            raise DispatchRateLimited(exc.retry_after_seconds) from exc

        return view


__all__ = [
    "ConnectionNotFound",
    "ConnectionResolver",
    "DispatchRateLimited",
    "Dispatcher",
    "InMemoryConnectionResolver",
    "MutableConnectionResolver",
    "ResolvedConnection",
]

"""The dispatched-run side-store.

The ``cf.results.*`` envelope does not carry the original ``RunRequest``,
so to re-enqueue a retryable failure the orchestrator must have remembered
the request when it was first dispatched. This module defines that store:
a :class:`RetryStore` Protocol plus an in-memory implementation for tests
and dev. The durable SQL implementation lives in ``retry_orchestrator.db``.

Lifecycle of a row:

- ``remember`` on dispatch  → status ``dispatched``.
- result ``ok``/``terminal`` → ``forget`` (evicted).
- result ``retryable``       → ``schedule_retry`` (status ``retry_pending``,
  ``next_attempt_at`` set, request stamped with the *next* attempt).
- backoff elapsed            → ``claim_due`` flips it back to ``dispatched``
  and the caller re-publishes it (same ``run_id``).
- never resolved            → ``sweep_orphans`` evicts stale ``dispatched``
  rows after a TTL.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from runtime_worker import RunRequest

STATUS_DISPATCHED = "dispatched"
STATUS_RETRY_PENDING = "retry_pending"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class PendingRun:
    """One in-flight run the orchestrator is tracking."""

    run_id: str
    tenant: str
    connector: str
    capability: str
    request: RunRequest
    attempt: int
    status: str
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime | None = None
    last_error_type: str | None = None
    last_error_message: str | None = None


@runtime_checkable
class RetryStore(Protocol):
    """Durable-ish map of ``run_id -> PendingRun``."""

    async def remember(self, request: RunRequest) -> None:
        """Record (or refresh) a dispatched run, keyed by ``run_id``."""
        ...

    async def get(self, run_id: str) -> PendingRun | None:
        ...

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
        """Mark a run for retry at ``next_attempt_at`` with the stamped request."""
        ...

    async def forget(self, run_id: str) -> None:
        ...

    async def claim_due(self, now: datetime, limit: int) -> list[PendingRun]:
        """Return + claim retry_pending rows whose backoff has elapsed.

        Claiming flips them to ``dispatched`` so a concurrent poll or a
        re-delivered result does not double-publish the same retry.
        """
        ...

    async def sweep_orphans(self, older_than: datetime) -> int:
        """Evict ``dispatched`` rows last updated before ``older_than``."""
        ...

    async def size(self) -> int:
        ...


class InMemoryRetryStore:
    """Dict-backed store. Loses state on restart — fine for tests/dev.

    Accepts an optional ``now`` clock so tests can drive its timestamps in
    lock-step with the orchestrator's clock (the orphan sweep compares the
    two, so they must agree).
    """

    __slots__ = ("_now", "_rows")

    def __init__(self, *, now: Callable[[], datetime] | None = None) -> None:
        self._rows: dict[str, PendingRun] = {}
        self._now = now or _utcnow

    async def remember(self, request: RunRequest) -> None:
        now = self._now()
        existing = self._rows.get(request.run_id)
        if existing is not None:
            existing.request = request
            existing.attempt = max(existing.attempt, request.attempt)
            existing.status = STATUS_DISPATCHED
            existing.next_attempt_at = None
            existing.updated_at = now
            return
        self._rows[request.run_id] = PendingRun(
            run_id=request.run_id,
            tenant=request.tenant,
            connector=request.connector,
            capability=request.capability,
            request=request,
            attempt=request.attempt,
            status=STATUS_DISPATCHED,
            created_at=now,
            updated_at=now,
        )

    async def get(self, run_id: str) -> PendingRun | None:
        return self._rows.get(run_id)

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
        now = self._now()
        row = self._rows.get(run_id)
        if row is None:
            row = PendingRun(
                run_id=run_id,
                tenant=request.tenant,
                connector=request.connector,
                capability=request.capability,
                request=request,
                attempt=attempt,
                status=STATUS_RETRY_PENDING,
                created_at=now,
                updated_at=now,
            )
            self._rows[run_id] = row
        row.request = request
        row.attempt = attempt
        row.status = STATUS_RETRY_PENDING
        row.next_attempt_at = next_attempt_at
        row.last_error_type = error_type
        row.last_error_message = error_message
        row.updated_at = now

    async def forget(self, run_id: str) -> None:
        self._rows.pop(run_id, None)

    async def claim_due(self, now: datetime, limit: int) -> list[PendingRun]:
        if limit <= 0:
            return []
        due = [
            row
            for row in self._rows.values()
            if row.status == STATUS_RETRY_PENDING
            and row.next_attempt_at is not None
            and row.next_attempt_at <= now
        ]
        due.sort(key=lambda r: (r.next_attempt_at or now))
        claimed = due[:limit]
        for row in claimed:
            row.status = STATUS_DISPATCHED
            row.next_attempt_at = None
            row.updated_at = now
        return claimed

    async def sweep_orphans(self, older_than: datetime) -> int:
        stale = [
            run_id
            for run_id, row in self._rows.items()
            if row.status == STATUS_DISPATCHED and row.updated_at < older_than
        ]
        for run_id in stale:
            self._rows.pop(run_id, None)
        return len(stale)

    async def size(self) -> int:
        return len(self._rows)


__all__ = [
    "STATUS_DISPATCHED",
    "STATUS_RETRY_PENDING",
    "InMemoryRetryStore",
    "PendingRun",
    "RetryStore",
]

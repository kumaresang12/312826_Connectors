"""The retry orchestrator: turns results into retries or dead-letters.

This is the IO-bearing coordinator. It depends only on small protocols
(:class:`~retry_orchestrator.store.RetryStore`, :class:`Publisher`) and an
injected clock, so it is fully exercisable with in-memory fakes — the
Kafka/SQL wiring is assembled around it in ``composition.py``.

Three entry points, one per event the process reacts to:

- :meth:`on_request` — a run was dispatched onto ``cf.runs.*``; remember it.
- :meth:`on_result`  — a run finished; retry, dead-letter, or forget it.
- :meth:`drain_due`  — the poll loop tick; re-publish retries whose
  backoff has elapsed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from cf_sdk.retry import RetryPolicy
from runtime_worker import RunRequest, RunResult

from retry_orchestrator.core import decide_retry
from retry_orchestrator.store import RetryStore

log = logging.getLogger(__name__)

# The wire statuses we react to. Anything terminal was already DLQ'd by
# the worker; anything ok is done. Only retryable needs us.
_RETRYABLE = "retryable_error"


@runtime_checkable
class Publisher(Protocol):
    """Where the orchestrator sends re-enqueues and dead-letters."""

    async def publish_run(self, request: RunRequest) -> None:
        """Re-enqueue a run onto ``cf.runs.{connector}``."""
        ...

    async def publish_dlq(self, request: RunRequest, result: RunResult) -> None:
        """Dead-letter a run onto ``cf.dlq.{connector}``."""
        ...


class InMemoryPublisher:
    """Records publishes for assertions in tests."""

    __slots__ = ("dlq", "runs")

    def __init__(self) -> None:
        self.runs: list[RunRequest] = []
        self.dlq: list[tuple[RunRequest, RunResult]] = []

    async def publish_run(self, request: RunRequest) -> None:
        self.runs.append(request)

    async def publish_dlq(self, request: RunRequest, result: RunResult) -> None:
        self.dlq.append((request, result))


def _retry_after_hint(result: RunResult) -> float | None:
    """Best-effort ``Retry-After`` from the failure envelope.

    The result envelope carries only ``error_type`` / ``error_message``
    strings today (no structured ``retry_after_seconds``), so there is
    nothing reliable to parse — return ``None`` and let the backoff policy
    decide. Kept as a seam so a future envelope field can feed the hint
    without touching the decision core.
    """
    return None


class RetryOrchestrator:
    """Coordinates the retry lifecycle off injected store + publisher."""

    __slots__ = ("_max_attempts", "_now", "_policy", "_publisher", "_store")

    def __init__(
        self,
        *,
        store: RetryStore,
        publisher: Publisher,
        policy: RetryPolicy,
        max_attempts: int,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._publisher = publisher
        self._policy = policy
        self._max_attempts = max_attempts
        self._now = now or (lambda: datetime.now(UTC))

    async def on_request(self, request: RunRequest) -> None:
        """Remember a dispatched run so a later failure can be retried."""
        await self._store.remember(request)

    async def on_result(self, result: RunResult) -> None:
        """Retry, dead-letter, or forget a finished run."""
        if result.status != _RETRYABLE:
            # ok → done; terminal_error → already dead-lettered by the
            # worker. Either way, stop tracking it.
            await self._store.forget(result.run_id)
            return

        pending = await self._store.get(result.run_id)
        if pending is None:
            # We never saw the dispatch (started after it, or it predates
            # this instance). Without the original request we cannot build
            # a faithful re-enqueue or DLQ envelope, so log + drop. This is
            # no worse than the pre-A-P2 behaviour for that one run.
            log.warning(
                "retryable result for unknown run %s (%s.%s) — no cached "
                "request to retry; dropping",
                result.run_id,
                result.connector,
                result.capability,
            )
            return

        # The attempt that just ran is authoritative from the worker's
        # result; fall back to what we stored at dispatch.
        attempt = max(result.attempts, pending.attempt)
        decision = decide_retry(
            attempt=attempt,
            max_attempts=self._max_attempts,
            policy=self._policy,
            retry_after_hint=_retry_after_hint(result),
        )

        if decision.action == "dead_letter":
            log.info(
                "run %s (%s.%s) exhausted retries (%s) — dead-lettering",
                result.run_id,
                result.connector,
                result.capability,
                decision.reason,
            )
            await self._publisher.publish_dlq(pending.request, result)
            await self._store.forget(result.run_id)
            return

        next_request = pending.request.model_copy(
            update={"attempt": decision.next_attempt, "dispatched_at": None}
        )
        next_at = self._now() + timedelta(seconds=decision.delay_seconds)
        await self._store.schedule_retry(
            result.run_id,
            request=next_request,
            attempt=decision.next_attempt,
            next_attempt_at=next_at,
            error_type=result.error_type,
            error_message=result.error_message,
        )
        log.info(
            "run %s (%s.%s) scheduled retry attempt=%d in %.2fs",
            result.run_id,
            result.connector,
            result.capability,
            decision.next_attempt,
            decision.delay_seconds,
        )

    async def drain_due(self, *, limit: int = 100) -> int:
        """Re-publish retries whose backoff has elapsed. Returns count."""
        due = await self._store.claim_due(self._now(), limit)
        for pending in due:
            await self._publisher.publish_run(pending.request)
            log.info(
                "re-enqueued run %s (%s.%s) attempt=%d",
                pending.run_id,
                pending.connector,
                pending.capability,
                pending.request.attempt,
            )
        return len(due)

    async def sweep_orphans(self, *, ttl_seconds: float) -> int:
        """Evict dispatched rows whose result never came back."""
        cutoff = self._now() - timedelta(seconds=ttl_seconds)
        return await self._store.sweep_orphans(cutoff)


__all__ = ["InMemoryPublisher", "Publisher", "RetryOrchestrator"]

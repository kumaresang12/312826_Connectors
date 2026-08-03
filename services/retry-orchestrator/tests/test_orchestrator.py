"""Unit tests for the RetryOrchestrator loop against in-memory adapters."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from cf_sdk.retry import RetryPolicy
from conftest import make_request, make_result  # type: ignore[import-not-found]
from retry_orchestrator.orchestrator import InMemoryPublisher, RetryOrchestrator
from retry_orchestrator.store import (
    STATUS_DISPATCHED,
    STATUS_RETRY_PENDING,
    InMemoryRetryStore,
)


class Clock:
    """A hand-cranked clock so backoff scheduling is deterministic."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 7, 20, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _build(
    *, max_attempts: int = 5
) -> tuple[RetryOrchestrator, InMemoryRetryStore, InMemoryPublisher, Clock]:
    clock = Clock()
    store = InMemoryRetryStore(now=clock)
    publisher = InMemoryPublisher()
    policy = RetryPolicy(
        max_attempts=max_attempts,
        base_delay=1.0,
        max_delay=60.0,
        rng=random.Random(7),
    )
    orch = RetryOrchestrator(
        store=store,
        publisher=publisher,
        policy=policy,
        max_attempts=max_attempts,
        now=clock,
    )
    return orch, store, publisher, clock


class TestRemember:
    @pytest.mark.asyncio
    async def test_on_request_remembers_dispatch(self) -> None:
        orch, store, _pub, _clk = _build()
        req = make_request()
        await orch.on_request(req)
        row = await store.get(req.run_id)
        assert row is not None
        assert row.status == STATUS_DISPATCHED
        assert row.attempt == 1


class TestForget:
    @pytest.mark.asyncio
    async def test_ok_result_evicts(self) -> None:
        orch, store, pub, _clk = _build()
        req = make_request()
        await orch.on_request(req)
        await orch.on_result(make_result(req, status="ok"))
        assert await store.get(req.run_id) is None
        assert pub.runs == []
        assert pub.dlq == []

    @pytest.mark.asyncio
    async def test_terminal_result_evicts_without_republishing(self) -> None:
        # terminal_error was already dead-lettered by the worker; the
        # orchestrator must not DLQ it again — just stop tracking it.
        orch, store, pub, _clk = _build()
        req = make_request()
        await orch.on_request(req)
        await orch.on_result(make_result(req, status="terminal_error"))
        assert await store.get(req.run_id) is None
        assert pub.dlq == []


class TestRetry:
    @pytest.mark.asyncio
    async def test_retryable_schedules_backoff(self) -> None:
        orch, store, pub, _clk = _build()
        req = make_request(attempt=1)
        await orch.on_request(req)
        await orch.on_result(make_result(req, status="retryable_error"))

        row = await store.get(req.run_id)
        assert row is not None
        assert row.status == STATUS_RETRY_PENDING
        assert row.attempt == 2
        assert row.next_attempt_at is not None
        assert row.request.attempt == 2
        assert row.request.dispatched_at is None
        # Not published until the backoff elapses.
        assert pub.runs == []

    @pytest.mark.asyncio
    async def test_drain_due_republishes_after_backoff(self) -> None:
        orch, store, pub, clock = _build()
        req = make_request(attempt=1)
        await orch.on_request(req)
        await orch.on_result(make_result(req, status="retryable_error"))

        # Before the backoff elapses, nothing is due.
        assert await orch.drain_due() == 0
        assert pub.runs == []

        clock.advance(3600)
        assert await orch.drain_due() == 1
        assert len(pub.runs) == 1
        republished = pub.runs[0]
        assert republished.run_id == req.run_id
        assert republished.attempt == 2
        # Config/secret refs preserved on the re-enqueue.
        assert republished.secret_refs == req.secret_refs
        assert republished.config_values == req.config_values
        # Row flipped back to dispatched (claimed), so a second drain is a no-op.
        row = await store.get(req.run_id)
        assert row is not None and row.status == STATUS_DISPATCHED
        assert await orch.drain_due() == 0

    @pytest.mark.asyncio
    async def test_exhausted_retries_dead_letters(self) -> None:
        orch, store, pub, _clk = _build(max_attempts=3)
        req = make_request(attempt=3)
        await orch.on_request(req)
        result = make_result(req, status="retryable_error", attempts=3)
        await orch.on_result(result)

        assert pub.runs == []
        assert len(pub.dlq) == 1
        dlq_req, dlq_res = pub.dlq[0]
        assert dlq_req.run_id == req.run_id
        assert dlq_res.status == "retryable_error"
        # Stop tracking once dead-lettered.
        assert await store.get(req.run_id) is None

    @pytest.mark.asyncio
    async def test_unknown_run_is_dropped_not_errored(self) -> None:
        orch, _store, pub, _clk = _build()
        # A retryable result with no prior dispatch cached.
        orphan = make_result(make_request(run_id="never-seen"), status="retryable_error")
        await orch.on_result(orphan)  # must not raise
        assert pub.runs == []
        assert pub.dlq == []

    @pytest.mark.asyncio
    async def test_full_lifecycle_climbs_then_dead_letters(self) -> None:
        """attempt 1→2→3 retries, attempt 3 failure dead-letters (max=3)."""
        orch, store, pub, clock = _build(max_attempts=3)
        req = make_request(attempt=1)

        # Attempt 1 dispatched + fails retryable → scheduled as attempt 2.
        await orch.on_request(req)
        await orch.on_result(make_result(req, status="retryable_error", attempts=1))
        clock.advance(3600)
        assert await orch.drain_due() == 1
        req2 = pub.runs[-1]
        assert req2.attempt == 2

        # Worker re-runs attempt 2, fails retryable → scheduled as attempt 3.
        await orch.on_request(req2)
        await orch.on_result(make_result(req2, status="retryable_error", attempts=2))
        clock.advance(3600)
        assert await orch.drain_due() == 1
        req3 = pub.runs[-1]
        assert req3.attempt == 3

        # Worker re-runs attempt 3, fails retryable → exhausted → DLQ.
        await orch.on_request(req3)
        await orch.on_result(make_result(req3, status="retryable_error", attempts=3))
        assert len(pub.dlq) == 1
        assert await store.get(req.run_id) is None


class TestSweep:
    @pytest.mark.asyncio
    async def test_sweep_evicts_stale_dispatched_rows(self) -> None:
        orch, store, _pub, clock = _build()
        req = make_request()
        await orch.on_request(req)
        # Nothing stale yet.
        assert await orch.sweep_orphans(ttl_seconds=60) == 0
        assert await store.get(req.run_id) is not None
        # Advance well past the TTL; the dispatched row is now an orphan.
        clock.advance(120)
        assert await orch.sweep_orphans(ttl_seconds=60) == 1
        assert await store.get(req.run_id) is None

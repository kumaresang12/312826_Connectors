"""Unit tests for ``SchedulerService`` \u2014 backpressure + fan-out.

The service is transport-agnostic; we wire a list-appending callback
as the ``accept`` sink so we can assert exactly which submissions made
it through the rate limiter.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from runtime_worker import RunRequest
from scheduler import (
    InMemoryBucketStore,
    SchedulerRateLimited,
    SchedulerService,
)


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def _req(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "echo",
        "connector_version": "0.1.0",
        "capability": "run",
        "config_values": {},
        "secret_refs": {},
        "input": {},
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


async def _make_service(
    clock: _Clock,
    *,
    capacity: float = 3.0,
    refill_rate: float = 1.0,
) -> tuple[SchedulerService, list[RunRequest]]:
    accepted: list[RunRequest] = []

    async def accept(request: RunRequest) -> None:
        accepted.append(request)

    service = SchedulerService(
        accept=accept,
        store=InMemoryBucketStore(now=clock),
        capacity=capacity,
        refill_rate=refill_rate,
    )
    return service, accepted


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_rejects_non_positive_capacity() -> None:
    with pytest.raises(ValueError):
        SchedulerService(accept=lambda _: None, capacity=0, refill_rate=1)


def test_rejects_non_positive_refill_rate() -> None:
    with pytest.raises(ValueError):
        SchedulerService(accept=lambda _: None, capacity=1, refill_rate=0)


# ---------------------------------------------------------------------------
# Accept path
# ---------------------------------------------------------------------------


async def test_submit_accepts_within_capacity() -> None:
    clock = _Clock()
    service, accepted = await _make_service(clock, capacity=3, refill_rate=1)

    for i in range(3):
        await service.submit(_req(run_id=f"r{i}", idempotency_key=f"i{i}"))

    assert [r.run_id for r in accepted] == ["r0", "r1", "r2"]


# ---------------------------------------------------------------------------
# Reject path
# ---------------------------------------------------------------------------


async def test_submit_rejects_when_bucket_dry() -> None:
    clock = _Clock()
    service, accepted = await _make_service(clock, capacity=2, refill_rate=1)

    await service.submit(_req(run_id="r0", idempotency_key="i0"))
    await service.submit(_req(run_id="r1", idempotency_key="i1"))

    with pytest.raises(SchedulerRateLimited) as excinfo:
        await service.submit(_req(run_id="r2", idempotency_key="i2"))
    # Retry hint matches 1 / refill_rate.
    assert excinfo.value.retry_after_seconds == pytest.approx(1.0)
    # The rejected request must NOT have been forwarded downstream.
    assert [r.run_id for r in accepted] == ["r0", "r1"]


async def test_submit_recovers_after_refill() -> None:
    clock = _Clock()
    service, accepted = await _make_service(clock, capacity=1, refill_rate=2)

    await service.submit(_req(run_id="r0", idempotency_key="i0"))
    with pytest.raises(SchedulerRateLimited):
        await service.submit(_req(run_id="r1", idempotency_key="i1"))

    # Advance past one token's worth of refill.
    clock.advance(0.6)
    await service.submit(_req(run_id="r2", idempotency_key="i2"))
    assert [r.run_id for r in accepted] == ["r0", "r2"]


# ---------------------------------------------------------------------------
# Isolation between (tenant, connector) keys
# ---------------------------------------------------------------------------


async def test_buckets_isolated_per_tenant_and_connector() -> None:
    clock = _Clock()
    service, accepted = await _make_service(clock, capacity=1, refill_rate=1)

    # Two different connectors under the same tenant \u2014 both should be
    # accepted despite the capacity being 1 per bucket.
    await service.submit(_req(run_id="r0", connector="echo", idempotency_key="i0"))
    await service.submit(_req(run_id="r1", connector="other", idempotency_key="i1"))

    # A second submission to ``echo`` must now be rejected (same bucket).
    with pytest.raises(SchedulerRateLimited):
        await service.submit(_req(run_id="r2", connector="echo", idempotency_key="i2"))

    assert {r.run_id for r in accepted} == {"r0", "r1"}


async def test_buckets_isolated_per_tenant() -> None:
    clock = _Clock()
    service, accepted = await _make_service(clock, capacity=1, refill_rate=1)

    await service.submit(_req(tenant="acme", run_id="r0", idempotency_key="i0"))
    # Different tenant, same connector \u2014 fresh bucket.
    await service.submit(_req(tenant="globex", run_id="r1", idempotency_key="i1"))
    assert {r.run_id for r in accepted} == {"r0", "r1"}


# ---------------------------------------------------------------------------
# End-to-end wiring: scheduler \u2192 InMemoryBus \u2192 runtime worker
# ---------------------------------------------------------------------------


async def test_submit_can_target_in_memory_bus() -> None:
    """Prove the scheduler wires to the runtime-worker's own bus.

    This is the smallest end-to-end assertion for the runtime plane
    in Slice 2.8: the scheduler produces to the exact ``Source`` a
    worker consumes from.
    """
    from runtime_worker import InMemoryBus

    bus = InMemoryBus()
    clock = _Clock()

    service = SchedulerService(
        accept=bus.submit,
        store=InMemoryBucketStore(now=clock),
        capacity=5,
        refill_rate=1,
    )
    await service.submit(_req(run_id="pipe-1", idempotency_key="pipe-1"))
    # The request landed on the bus \u2014 a worker consuming ``bus.stream()``
    # would pick it up unchanged.
    received: list[str] = []
    async for req in bus.stream():
        received.append(req.run_id)
        await bus.close()
    assert received == ["pipe-1"]

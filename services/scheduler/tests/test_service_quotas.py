"""SchedulerService quota-registry integration (Phase 5.2).

The service must:

* Consult the ``QuotaRegistry`` before enforcing token-bucket
  backpressure so per-tenant / per-connector overrides win.
* Fall back to the scheduler-wide defaults when the registry has no
  entry for a submission.
* Never partially apply an override: the same ``(capacity, refill_rate)``
  pair must be used for both the bucket ``get_or_create`` call and the
  ``SchedulerRateLimited.retry_after_seconds`` hint.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from runtime_worker import RunRequest
from scheduler import (
    InMemoryBucketStore,
    InMemoryQuotaRegistry,
    SchedulerRateLimited,
    SchedulerService,
    TenantQuota,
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
        "run_id": "run-q",
        "tenant": "acme",
        "connector": "salesforce",
        "connector_version": "0.1.0",
        "capability": "sync",
        "config_values": {},
        "secret_refs": {},
        "input": {},
        "idempotency_key": "idem-q",
        "trace_id": "trace-q",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


async def _service(
    *,
    quotas: InMemoryQuotaRegistry | None = None,
    default_capacity: float = 3.0,
    default_refill: float = 1.0,
) -> tuple[SchedulerService, list[RunRequest], _Clock]:
    clock = _Clock()
    accepted: list[RunRequest] = []

    async def accept(request: RunRequest) -> None:
        accepted.append(request)

    service = SchedulerService(
        accept=accept,
        store=InMemoryBucketStore(now=clock),
        quotas=quotas,
        capacity=default_capacity,
        refill_rate=default_refill,
    )
    return service, accepted, clock


# ---------------------------------------------------------------------------
# Registry-driven capacity
# ---------------------------------------------------------------------------


async def test_no_registry_uses_defaults() -> None:
    service, accepted, _ = await _service(default_capacity=2.0, default_refill=1.0)
    # Two submissions fit the default bucket.
    await service.submit(_req(run_id="a"))
    await service.submit(_req(run_id="b"))
    assert [r.run_id for r in accepted] == ["a", "b"]
    # Third overflows.
    with pytest.raises(SchedulerRateLimited):
        await service.submit(_req(run_id="c"))


async def test_registry_default_widens_capacity() -> None:
    quotas = InMemoryQuotaRegistry()
    await quotas.set("acme", None, TenantQuota(capacity=5.0, refill_rate=1.0))
    service, accepted, _ = await _service(
        quotas=quotas, default_capacity=2.0, default_refill=1.0
    )
    # Registry raises the tenant's capacity from 2 to 5, so 5 submissions land.
    for i in range(5):
        await service.submit(_req(run_id=f"r{i}"))
    assert len(accepted) == 5
    with pytest.raises(SchedulerRateLimited):
        await service.submit(_req(run_id="over"))


async def test_registry_per_connector_narrows() -> None:
    quotas = InMemoryQuotaRegistry()
    await quotas.set("acme", None, TenantQuota(capacity=5.0, refill_rate=1.0))
    await quotas.set(
        "acme", "salesforce", TenantQuota(capacity=1.0, refill_rate=0.5)
    )
    service, accepted, _ = await _service(
        quotas=quotas, default_capacity=2.0, default_refill=1.0
    )
    # Salesforce override caps capacity at 1.
    await service.submit(_req(connector="salesforce", run_id="s0"))
    with pytest.raises(SchedulerRateLimited) as exc_info:
        await service.submit(_req(connector="salesforce", run_id="s1"))
    # retry_after uses the connector's refill_rate (0.5), not the default (1.0).
    assert exc_info.value.retry_after_seconds == pytest.approx(1.0 / 0.5, abs=1e-9)

    # But hubspot still uses the tenant-wide default (5).
    for i in range(5):
        await service.submit(_req(connector="hubspot", run_id=f"h{i}"))
    assert [r.run_id for r in accepted if r.connector == "hubspot"] == [
        f"h{i}" for i in range(5)
    ]


async def test_missing_tenant_falls_back_to_defaults() -> None:
    quotas = InMemoryQuotaRegistry()
    # Configure a different tenant only.
    await quotas.set("other", None, TenantQuota(capacity=100.0, refill_rate=10.0))
    service, accepted, _ = await _service(
        quotas=quotas, default_capacity=2.0, default_refill=1.0
    )
    # Acme sees defaults.
    await service.submit(_req(run_id="a"))
    await service.submit(_req(run_id="b"))
    with pytest.raises(SchedulerRateLimited):
        await service.submit(_req(run_id="c"))
    assert len(accepted) == 2


async def test_retry_after_matches_effective_refill_rate() -> None:
    quotas = InMemoryQuotaRegistry()
    await quotas.set(
        "acme", "salesforce", TenantQuota(capacity=1.0, refill_rate=4.0)
    )
    service, _, _ = await _service(quotas=quotas)
    await service.submit(_req(connector="salesforce", run_id="a"))
    with pytest.raises(SchedulerRateLimited) as exc_info:
        await service.submit(_req(connector="salesforce", run_id="b"))
    # 1 / 4.0 s = 0.25 s.
    assert exc_info.value.retry_after_seconds == pytest.approx(0.25, abs=1e-9)

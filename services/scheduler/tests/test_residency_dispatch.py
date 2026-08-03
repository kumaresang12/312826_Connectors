"""Phase 12: residency-pinned pool selection in the scheduler.

Covers:
* Phase-11-compatible path -- no selector wired => behaviour unchanged.
* Selector wired without residency policy => tenant's first pool.
* Selector wired with a matching egress pool => that pool.
* Selector wired with an unmatched egress pool =>
  ``SchedulerResidencyViolation``.
* Residency check runs *before* the token bucket -- an exhausted
  bucket does not mask a residency violation.
* The accepted ``RunRequest`` is stamped with ``target_pool`` before
  it reaches the sink.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cf_core.residency import DataClass, ResidencyPolicy
from runtime_worker import RunRequest
from scheduler import (
    InMemoryBucketStore,
    InMemoryPoolSelector,
    SchedulerRateLimited,
    SchedulerResidencyViolation,
    SchedulerService,
)


def _req(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "echo",
        "connector_version": "0.1.0",
        "capability": "run",
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


def _sink() -> tuple[list[RunRequest], object]:
    accepted: list[RunRequest] = []

    async def accept(request: RunRequest) -> None:
        accepted.append(request)

    return accepted, accept


async def _no_policy(_c: str, _v: str) -> ResidencyPolicy | None:
    return None


async def _gxp_policy(_c: str, _v: str) -> ResidencyPolicy | None:
    return ResidencyPolicy(
        data_classes=frozenset({DataClass.GXP}),
        egress_pools=("eu-west-1",),
        cross_border_block=True,
    )


async def _wrong_pool_policy(_c: str, _v: str) -> ResidencyPolicy | None:
    return ResidencyPolicy(
        data_classes=frozenset({DataClass.PHI}),
        egress_pools=("cn-north-1",),
    )


@pytest.mark.asyncio
async def test_no_pool_selector_keeps_phase11_behaviour() -> None:
    accepted, accept = _sink()
    svc = SchedulerService(accept=accept)
    await svc.submit(_req())
    assert len(accepted) == 1
    assert accepted[0].target_pool is None


@pytest.mark.asyncio
async def test_policy_egress_pool_is_stamped_on_request() -> None:
    accepted, accept = _sink()
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1", "cn-north-1": "cn-north-1"},
        tenant_pools={"acme": ("eu-west-1", "cn-north-1")},
    )
    svc = SchedulerService(
        accept=accept,
        pool_selector=selector,
        residency_lookup=_gxp_policy,
    )
    await svc.submit(_req())
    assert len(accepted) == 1
    assert accepted[0].target_pool == "eu-west-1"


@pytest.mark.asyncio
async def test_no_policy_returns_tenants_first_pool() -> None:
    accepted, accept = _sink()
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1"},
        tenant_pools={"acme": ("eu-west-1",)},
    )
    svc = SchedulerService(
        accept=accept,
        pool_selector=selector,
        residency_lookup=_no_policy,
    )
    await svc.submit(_req())
    assert accepted[0].target_pool == "eu-west-1"


@pytest.mark.asyncio
async def test_no_matching_pool_raises_residency_violation() -> None:
    accepted, accept = _sink()
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1"},
        tenant_pools={"acme": ("eu-west-1",)},
    )
    svc = SchedulerService(
        accept=accept,
        pool_selector=selector,
        residency_lookup=_wrong_pool_policy,
    )
    with pytest.raises(SchedulerResidencyViolation) as exc:
        await svc.submit(_req())
    assert exc.value.tenant == "acme"
    assert exc.value.wanted == ("cn-north-1",)
    assert exc.value.available == ("eu-west-1",)
    assert accepted == []


@pytest.mark.asyncio
async def test_tenant_with_no_pools_raises_residency_violation() -> None:
    async def _noop(_r: RunRequest) -> None:
        return None

    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1"},
        tenant_pools={},
    )
    svc = SchedulerService(
        accept=_noop,
        pool_selector=selector,
        residency_lookup=_no_policy,
    )
    with pytest.raises(SchedulerResidencyViolation):
        await svc.submit(_req())


@pytest.mark.asyncio
async def test_residency_check_runs_before_token_bucket() -> None:
    """An exhausted bucket must not mask a residency violation.

    We construct a service with capacity=1 and consume it with an
    allowed request, then submit a *different* connector whose
    residency does not match. The residency error must fire before
    the SchedulerRateLimited that the bucket would produce.
    """
    accepted, accept = _sink()
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1"},
        tenant_pools={"acme": ("eu-west-1",)},
    )

    async def lookup(connector: str, _v: str) -> ResidencyPolicy | None:
        if connector == "echo":
            return None
        return ResidencyPolicy(
            data_classes=frozenset({DataClass.PHI}),
            egress_pools=("cn-north-1",),
        )

    svc = SchedulerService(
        accept=accept,
        store=InMemoryBucketStore(),
        capacity=1.0,
        refill_rate=0.001,  # essentially never refills within the test
        pool_selector=selector,
        residency_lookup=lookup,
    )
    # Burn the only token on an allowed run.
    await svc.submit(_req(connector="echo"))
    # A non-compliant connector must trip the residency error, NOT
    # the rate limiter.
    with pytest.raises(SchedulerResidencyViolation):
        await svc.submit(_req(connector="phi-sink", idempotency_key="k2"))
    # And the bucket really was empty -- a compliant follow-up hits
    # SchedulerRateLimited.
    with pytest.raises(SchedulerRateLimited):
        await svc.submit(
            _req(connector="echo", run_id="run-2", idempotency_key="k3")
        )


@pytest.mark.asyncio
async def test_selector_without_lookup_treats_policy_as_none() -> None:
    """A caller can wire a selector without a lookup; every run then
    uses the tenant's first pool."""
    accepted, accept = _sink()
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1"},
        tenant_pools={"acme": ("eu-west-1",)},
    )
    svc = SchedulerService(accept=accept, pool_selector=selector)
    await svc.submit(_req())
    assert accepted[0].target_pool == "eu-west-1"

"""Phase 12 exit criterion: a GxP-tagged tenant cannot run outside
its residency pool.

This is the platform-level assertion the roadmap names:

  > A GxP-tagged tenant's connector cannot run outside its residency
  > pool; a PII-classified record cannot leave the platform without
  > a redaction pass; residency-violation refusals produce
  > actionable audit records.

It exercises the whole scheduler -> pool selector -> ResidencyPolicy
chain end-to-end, then a REST response path to demonstrate DLP
refusal on the return leg.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from cf_core.residency import DataClass, ResidencyPolicy
from cf_dlp import PROFILE_STRICT, DlpProfile, RegexScanner
from runtime_worker import RunRequest
from scheduler import (
    InMemoryPoolSelector,
    SchedulerResidencyViolation,
    SchedulerService,
)
from northbound_rest import (
    Dispatcher,
    InMemoryConnectionResolver,
    InMemoryRunRegistry,
    RunView,
    create_app,
)
from northbound_rest.registry import RunRegistry, utcnow


def _req(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "gxp-tenant",
        "connector": "batch-records",
        "connector_version": "1.0.0",
        "capability": "list_batches",
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


async def _gxp_lookup(_c: str, _v: str) -> ResidencyPolicy | None:
    return ResidencyPolicy(
        data_classes=frozenset({DataClass.GXP}),
        egress_pools=("eu-west-1",),
        cross_border_block=True,
    )


@pytest.mark.asyncio
async def test_gxp_run_denied_when_tenant_has_no_eu_pool() -> None:
    """The exit-criterion assertion in its purest form."""
    accepted: list[RunRequest] = []

    async def accept(request: RunRequest) -> None:
        accepted.append(request)

    selector = InMemoryPoolSelector(
        pools={
            "eu-west-1": "eu-west-1",
            "us-east-1": "us-east-1",
            "cn-north-1": "cn-north-1",
        },
        tenant_pools={"gxp-tenant": ("us-east-1", "cn-north-1")},
    )
    svc = SchedulerService(
        accept=accept,
        pool_selector=selector,
        residency_lookup=_gxp_lookup,
    )
    with pytest.raises(SchedulerResidencyViolation) as exc:
        await svc.submit(_req())
    assert exc.value.tenant == "gxp-tenant"
    assert exc.value.wanted == ("eu-west-1",)
    assert set(exc.value.available) == {"us-east-1", "cn-north-1"}
    # And the run never reached the bus.
    assert accepted == []


@pytest.mark.asyncio
async def test_gxp_run_accepted_when_tenant_has_eu_pool() -> None:
    accepted: list[RunRequest] = []

    async def accept(request: RunRequest) -> None:
        accepted.append(request)

    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu-west-1", "us-east-1": "us-east-1"},
        tenant_pools={"gxp-tenant": ("eu-west-1", "us-east-1")},
    )
    svc = SchedulerService(
        accept=accept,
        pool_selector=selector,
        residency_lookup=_gxp_lookup,
    )
    await svc.submit(_req())
    assert len(accepted) == 1
    assert accepted[0].target_pool == "eu-west-1"


# ---------------------------------------------------------------------------
# Second half of the exit criterion: PII cannot leave the platform
# without a redaction pass.
# ---------------------------------------------------------------------------


def _profile_for(_tenant: str | None) -> DlpProfile:
    return PROFILE_STRICT


@pytest_asyncio.fixture
async def rest_client() -> AsyncIterator[tuple[AsyncClient, RunRegistry]]:
    registry = InMemoryRunRegistry()
    resolver = InMemoryConnectionResolver()
    dispatcher = Dispatcher(
        resolver=resolver, scheduler=None, registry=registry  # type: ignore[arg-type]
    )
    app: FastAPI = create_app(
        dispatcher=dispatcher,
        registry=registry,
        dlp_scanner=RegexScanner(),
        dlp_profile_for=_profile_for,
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c, registry


@pytest.mark.asyncio
async def test_pii_bearing_response_is_redacted_before_it_leaves(
    rest_client: tuple[AsyncClient, RunRegistry],
) -> None:
    client, registry = rest_client
    await registry.register(
        RunView(
            run_id="run-pii-e2e",
            tenant="gxp-tenant",
            connection_id="conn-1",
            capability="notify",
            idempotency_key="idem-1",
            status="failed",
            error_message="failed to notify jane@example.com",
            created_at=utcnow(),
            finished_at=utcnow(),
        )
    )
    r = await client.get("/v1/runs/run-pii-e2e")
    assert r.status_code == 200
    body = r.json()
    assert "jane@example.com" not in body["error_message"]
    assert "[EMAIL]" in body["error_message"]

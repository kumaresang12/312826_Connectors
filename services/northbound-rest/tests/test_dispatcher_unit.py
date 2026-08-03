"""Unit tests for the dispatcher and its collaborators."""

from __future__ import annotations

import pytest
from runtime_worker import InMemoryBus
from scheduler.service import SchedulerService

from northbound_rest import (
    ActionRequest,
    ConnectionNotFound,
    DispatchRateLimited,
    Dispatcher,
    InMemoryConnectionResolver,
    InMemoryRunRegistry,
    ResolvedConnection,
)

pytestmark = pytest.mark.asyncio


def _build_deps(*, capacity: float = 10.0, refill: float = 5.0) -> tuple[
    InMemoryBus, InMemoryConnectionResolver, SchedulerService, InMemoryRunRegistry
]:
    bus = InMemoryBus()
    resolver = InMemoryConnectionResolver(
        {
            "c1": ResolvedConnection(
                tenant="acme",
                connector="shopify",
                connector_version="1.0.0",
                config_values={"shop": "acme"},
                secret_refs={},
            )
        }
    )
    registry = InMemoryRunRegistry()

    async def accept(req: object) -> None:
        await bus.submit(req)  # type: ignore[arg-type]

    scheduler = SchedulerService(accept=accept, capacity=capacity, refill_rate=refill)
    return bus, resolver, scheduler, registry


async def test_dispatch_builds_run_request() -> None:
    bus, resolver, scheduler, registry = _build_deps()
    dispatcher = Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)

    view = await dispatcher.dispatch(
        connection_id="c1",
        capability="list_orders",
        idempotency_key="k1",
        principal="user:alice",
        body=ActionRequest(input={"limit": 5}),
    )
    assert view.status == "pending"
    assert view.tenant == "acme"

    # Grab the RunRequest the scheduler forwarded.
    req = await bus._requests.get()  # type: ignore[attr-defined]
    assert req is not None
    assert req.run_id == view.run_id
    assert req.connector == "shopify"
    assert req.connector_version == "1.0.0"
    assert req.capability == "list_orders"
    assert req.config_values == {"shop": "acme"}
    assert req.input == {"limit": 5}
    assert req.idempotency_key == "k1"
    assert req.attempt == 1
    assert req.trace_id == view.run_id  # default trace_id


async def test_dispatch_unknown_connection_raises() -> None:
    _, resolver, scheduler, registry = _build_deps()
    dispatcher = Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)

    with pytest.raises(ConnectionNotFound):
        await dispatcher.dispatch(
            connection_id="nope",
            capability="list_orders",
            idempotency_key="k",
            principal="anon",
            body=ActionRequest(),
        )


async def test_dispatch_rate_limit_rolls_back_registration() -> None:
    _, resolver, scheduler, registry = _build_deps(capacity=1.0, refill=0.1)
    dispatcher = Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)

    first = await dispatcher.dispatch(
        connection_id="c1",
        capability="list_orders",
        idempotency_key="ok",
        principal="anon",
        body=ActionRequest(),
    )
    assert first.status == "pending"

    with pytest.raises(DispatchRateLimited) as exc_info:
        await dispatcher.dispatch(
            connection_id="c1",
            capability="list_orders",
            idempotency_key="rejected",
            principal="anon",
            body=ActionRequest(),
        )
    assert exc_info.value.retry_after_seconds > 0

    # The rejected run should be recorded as failed for observability.
    replays = [
        v
        for v in registry._by_run_id.values()  # type: ignore[attr-defined]
        if v.idempotency_key == "rejected"
    ]
    assert len(replays) == 1
    assert replays[0].status == "failed"
    assert replays[0].error_type == "RateLimitedError"


async def test_dispatch_replay_short_circuits() -> None:
    bus, resolver, scheduler, registry = _build_deps()
    dispatcher = Dispatcher(resolver=resolver, scheduler=scheduler, registry=registry)

    first = await dispatcher.dispatch(
        connection_id="c1",
        capability="list_orders",
        idempotency_key="same",
        principal="anon",
        body=ActionRequest(input={"a": 1}),
    )
    second = await dispatcher.dispatch(
        connection_id="c1",
        capability="list_orders",
        idempotency_key="same",
        principal="anon",
        body=ActionRequest(input={"a": 999}),  # ignored on replay
    )
    assert second.run_id == first.run_id
    # Only ONE envelope emitted.
    assert bus._requests.qsize() == 1  # type: ignore[attr-defined]

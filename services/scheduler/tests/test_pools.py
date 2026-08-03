"""Unit tests for :class:`scheduler.pools.InMemoryPoolSelector`."""

from __future__ import annotations

import pytest

from cf_core.residency import DataClass, ResidencyPolicy
from cf_dlp.errors import ResidencyViolationError
from scheduler.pools import InMemoryPoolSelector, is_sensitive


@pytest.mark.asyncio
async def test_select_returns_intersection() -> None:
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu", "cn-north-1": "cn"},
        tenant_pools={"acme": ("eu-west-1", "cn-north-1")},
    )
    policy = ResidencyPolicy(egress_pools=("eu-west-1",))
    pool = await selector.select(
        tenant="acme",
        connector="c",
        connector_version="1.0.0",
        policy=policy,
    )
    assert pool == "eu-west-1"


@pytest.mark.asyncio
async def test_select_deterministic_when_multiple_pools_match() -> None:
    selector = InMemoryPoolSelector(
        pools={"a": "r1", "b": "r1", "c": "r1"},
        tenant_pools={"acme": ("c", "b", "a")},
    )
    policy = ResidencyPolicy(egress_pools=("a", "b", "c"))
    pool = await selector.select(
        tenant="acme",
        connector="c",
        connector_version="1.0.0",
        policy=policy,
    )
    assert pool == "a"


@pytest.mark.asyncio
async def test_select_no_policy_uses_tenant_first_pool() -> None:
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu"},
        tenant_pools={"acme": ("eu-west-1",)},
    )
    pool = await selector.select(
        tenant="acme",
        connector="c",
        connector_version="1.0.0",
        policy=None,
    )
    assert pool == "eu-west-1"


@pytest.mark.asyncio
async def test_select_raises_on_empty_intersection() -> None:
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu"},
        tenant_pools={"acme": ("eu-west-1",)},
    )
    with pytest.raises(ResidencyViolationError) as exc:
        await selector.select(
            tenant="acme",
            connector="c",
            connector_version="1.0.0",
            policy=ResidencyPolicy(egress_pools=("cn-north-1",)),
        )
    assert exc.value.wanted == ("cn-north-1",)
    assert exc.value.available == ("eu-west-1",)


@pytest.mark.asyncio
async def test_select_raises_when_tenant_has_no_pools() -> None:
    selector = InMemoryPoolSelector(
        pools={"eu-west-1": "eu"},
        tenant_pools={},
    )
    with pytest.raises(ResidencyViolationError):
        await selector.select(
            tenant="ghost",
            connector="c",
            connector_version="1.0.0",
            policy=None,
        )


def test_is_sensitive() -> None:
    assert not is_sensitive(None)
    assert not is_sensitive(ResidencyPolicy())
    assert not is_sensitive(
        ResidencyPolicy(data_classes=frozenset({DataClass.PUBLIC}))
    )
    assert is_sensitive(
        ResidencyPolicy(data_classes=frozenset({DataClass.PII}))
    )
    assert is_sensitive(
        ResidencyPolicy(
            data_classes=frozenset({DataClass.PUBLIC, DataClass.GXP})
        )
    )

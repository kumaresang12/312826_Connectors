"""QuotaRegistry unit tests (Phase 5.2)."""

from __future__ import annotations

import pytest

from scheduler import InMemoryQuotaRegistry, QuotaRegistry, TenantQuota


def test_in_memory_registry_satisfies_protocol() -> None:
    assert isinstance(InMemoryQuotaRegistry(), QuotaRegistry)


async def test_get_returns_none_for_unknown_tenant() -> None:
    reg = InMemoryQuotaRegistry()
    assert await reg.get("acme") is None
    assert await reg.get("acme", "salesforce") is None


async def test_set_then_get_default() -> None:
    reg = InMemoryQuotaRegistry()
    await reg.set("acme", None, TenantQuota(capacity=20.0, refill_rate=5.0))

    result = await reg.get("acme")
    assert result is not None
    assert result.capacity == 20.0
    assert result.refill_rate == 5.0

    # Per-connector lookup falls back to the tenant-wide default.
    result = await reg.get("acme", "salesforce")
    assert result is not None
    assert result.capacity == 20.0


async def test_per_connector_override_wins_over_default() -> None:
    reg = InMemoryQuotaRegistry()
    await reg.set("acme", None, TenantQuota(capacity=20.0, refill_rate=5.0))
    await reg.set("acme", "salesforce", TenantQuota(capacity=5.0, refill_rate=1.0))

    sf = await reg.get("acme", "salesforce")
    assert sf is not None
    assert sf.capacity == 5.0
    assert sf.refill_rate == 1.0

    # Other connectors still see the default.
    other = await reg.get("acme", "hubspot")
    assert other is not None
    assert other.capacity == 20.0


async def test_delete_removes_entry_and_returns_true() -> None:
    reg = InMemoryQuotaRegistry()
    await reg.set("acme", None, TenantQuota(capacity=20.0, refill_rate=5.0))
    assert await reg.delete("acme", None) is True
    assert await reg.get("acme") is None


async def test_delete_missing_entry_returns_false() -> None:
    reg = InMemoryQuotaRegistry()
    assert await reg.delete("acme", None) is False


async def test_list_for_tenant_snapshot() -> None:
    reg = InMemoryQuotaRegistry()
    await reg.set("acme", None, TenantQuota(capacity=20.0, refill_rate=5.0))
    await reg.set("acme", "salesforce", TenantQuota(capacity=5.0, refill_rate=1.0))

    snapshot = await reg.list_for_tenant("acme")
    assert set(snapshot.keys()) == {None, "salesforce"}
    assert snapshot[None].capacity == 20.0
    assert snapshot["salesforce"].capacity == 5.0

    # Mutating the returned dict must not corrupt registry state.
    snapshot.pop("salesforce")
    still_there = await reg.get("acme", "salesforce")
    assert still_there is not None


async def test_tenant_quota_rejects_non_positive() -> None:
    with pytest.raises(ValueError):
        TenantQuota(capacity=0.0, refill_rate=1.0)
    with pytest.raises(ValueError):
        TenantQuota(capacity=1.0, refill_rate=-1.0)

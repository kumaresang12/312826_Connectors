"""Subscription store + matching semantics."""

from __future__ import annotations

import pytest
from northbound_webhooks import InMemorySubscriptionStore, Subscription


def _make(
    *,
    tenant: str = "acme",
    connector: str | None = "shopify",
    capability: str | None = None,
    active: bool = True,
) -> Subscription:
    return Subscription(
        tenant_id=tenant,
        url="https://example.test/hook",  # type: ignore[arg-type]
        connector=connector,
        capability=capability,
        secret="s" * 40,
        active=active,
    )


class TestSubscriptionMatching:
    def test_matches_exact_tenant_connector(self) -> None:
        sub = _make()
        assert sub.matches(tenant_id="acme", connector="shopify", capability="orders")

    def test_rejects_wrong_tenant(self) -> None:
        sub = _make()
        assert not sub.matches(
            tenant_id="other", connector="shopify", capability="orders"
        )

    def test_rejects_wrong_connector(self) -> None:
        sub = _make(connector="shopify")
        assert not sub.matches(
            tenant_id="acme", connector="stripe", capability="orders"
        )

    def test_wildcard_connector_matches_any(self) -> None:
        sub = _make(connector=None)
        assert sub.matches(tenant_id="acme", connector="anything", capability="x")

    def test_wildcard_capability_matches_any(self) -> None:
        sub = _make(capability=None)
        assert sub.matches(tenant_id="acme", connector="shopify", capability="x")

    def test_specific_capability_filters(self) -> None:
        sub = _make(capability="orders.list")
        assert sub.matches(
            tenant_id="acme", connector="shopify", capability="orders.list"
        )
        assert not sub.matches(
            tenant_id="acme", connector="shopify", capability="orders.get"
        )

    def test_inactive_never_matches(self) -> None:
        sub = _make(active=False)
        assert not sub.matches(
            tenant_id="acme", connector="shopify", capability="orders"
        )


class TestInMemorySubscriptionStore:
    @pytest.mark.asyncio
    async def test_add_get_list_delete(self) -> None:
        store = InMemorySubscriptionStore()
        sub = _make()
        await store.add(sub)

        got = await store.get(sub.id)
        assert got is not None
        assert got.id == sub.id

        all_ = await store.list_all()
        assert len(all_) == 1

        assert await store.delete(sub.id) is True
        assert await store.get(sub.id) is None
        assert await store.delete(sub.id) is False  # idempotent

    @pytest.mark.asyncio
    async def test_add_rejects_duplicate_id(self) -> None:
        store = InMemorySubscriptionStore()
        sub = _make()
        await store.add(sub)
        with pytest.raises(ValueError, match="already exists"):
            await store.add(sub)

    @pytest.mark.asyncio
    async def test_matching_filters_by_tenant_and_connector(self) -> None:
        store = InMemorySubscriptionStore()
        a = _make(tenant="acme", connector="shopify")
        b = _make(tenant="acme", connector="stripe")
        c = _make(tenant="other", connector="shopify")
        for s in (a, b, c):
            await store.add(s)

        matches = await store.matching(
            tenant_id="acme", connector="shopify", capability="orders"
        )
        assert {m.id for m in matches} == {a.id}

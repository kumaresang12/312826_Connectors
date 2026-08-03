"""FastAPI admin surface tests."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
class TestHealth:
    async def test_health_reports_zero_state(self, client: AsyncClient) -> None:
        r = await client.get("/v1/webhooks/health")
        assert r.status_code == 200
        body = r.json()
        assert body["store"] == "InMemorySubscriptionStore"
        assert body["subscriptions"] == 0
        assert body["dead_letter_size"] == 0


@pytest.mark.asyncio
class TestSubscriptionCRUD:
    async def test_create_returns_secret_once(self, client: AsyncClient) -> None:
        r = await client.post(
            "/v1/webhooks/subscriptions",
            json={
                "tenant_id": "acme",
                "url": "https://example.test/hook",
                "connector": "shopify",
            },
        )
        assert r.status_code == 201
        body = r.json()
        # Secret is present on the create response.
        assert "secret" in body
        assert len(body["secret"]) >= 32
        assert body["id"].startswith("sub_")

        # But not on the list/get response.
        sub_id = body["id"]
        r = await client.get(f"/v1/webhooks/subscriptions/{sub_id}")
        assert r.status_code == 200
        assert "secret" not in r.json()

        r = await client.get("/v1/webhooks/subscriptions")
        assert r.status_code == 200
        listing = r.json()
        assert len(listing) == 1
        assert "secret" not in listing[0]

    async def test_create_accepts_explicit_secret(self, client: AsyncClient) -> None:
        r = await client.post(
            "/v1/webhooks/subscriptions",
            json={
                "tenant_id": "acme",
                "url": "https://example.test/hook",
                "secret": "x" * 40,
            },
        )
        assert r.status_code == 201
        assert r.json()["secret"] == "x" * 40

    async def test_create_rejects_short_secret(self, client: AsyncClient) -> None:
        r = await client.post(
            "/v1/webhooks/subscriptions",
            json={
                "tenant_id": "acme",
                "url": "https://example.test/hook",
                "secret": "too-short",
            },
        )
        assert r.status_code == 422

    async def test_create_rejects_bad_tenant(self, client: AsyncClient) -> None:
        r = await client.post(
            "/v1/webhooks/subscriptions",
            json={
                "tenant_id": "BAD_TENANT!",
                "url": "https://example.test/hook",
            },
        )
        assert r.status_code == 422

    async def test_delete_removes_and_returns_404_after(
        self, client: AsyncClient
    ) -> None:
        r = await client.post(
            "/v1/webhooks/subscriptions",
            json={"tenant_id": "acme", "url": "https://example.test/hook"},
        )
        sub_id = r.json()["id"]

        r = await client.delete(f"/v1/webhooks/subscriptions/{sub_id}")
        assert r.status_code == 204

        r = await client.get(f"/v1/webhooks/subscriptions/{sub_id}")
        assert r.status_code == 404

        r = await client.delete(f"/v1/webhooks/subscriptions/{sub_id}")
        assert r.status_code == 404

    async def test_get_unknown_is_404(self, client: AsyncClient) -> None:
        r = await client.get("/v1/webhooks/subscriptions/sub_does_not_exist")
        assert r.status_code == 404


@pytest.mark.asyncio
class TestDeadLetterEndpoint:
    async def test_dead_letter_starts_empty(self, client: AsyncClient) -> None:
        r = await client.get("/v1/webhooks/dead-letter")
        assert r.status_code == 200
        assert r.json() == []

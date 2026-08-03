"""Tests for the operator HTTP surface.

Note what is *not* tested here, because it does not exist: any endpoint
that accepts vendor traffic. ServiceNow never reaches this service —
the inbound edge is in the client's AWS account — and
``test_no_public_receiver_exists`` pins that down so a future change has
to be deliberate.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from southbound_events import InMemoryEventSource, InMemorySeenStore, Settings
from southbound_events.app import create_app
from southbound_events.models import InboundMessage
from southbound_events.sinks import RecordingSink


def _incident(sys_id: str = "abc123", *, updated: str = "2026-07-26 08:15:00") -> dict[str, Any]:
    return {
        "table": "incident",
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "operation": "insert",
        "number": "INC0012345",
    }


class TestAttribution:
    async def test_refuses_to_boot_without_a_tenant(self) -> None:
        """Better a failed start than events attributed to nobody."""
        with pytest.raises(ValueError, match="tenant and connection_id"):
            create_app(settings=Settings(connection_id="snow-prod"))

    async def test_refuses_to_boot_without_a_connection(self) -> None:
        with pytest.raises(ValueError, match="tenant and connection_id"):
            create_app(settings=Settings(tenant="acme"))


class TestHealth:
    async def test_reports_the_wired_components(self, client: AsyncClient) -> None:
        response = await client.get("/v1/inbound/health")
        assert response.status_code == 200
        body = response.json()
        assert body["source"] == "InMemoryEventSource"
        assert body["seen_store"] == "InMemorySeenStore"
        assert body["tenant"] == "acme"
        assert body["connection_id"] == "snow-prod"


class TestDrain:
    async def test_empty_queue_drains_to_zero(self, client: AsyncClient) -> None:
        response = await client.post("/v1/inbound/drain")
        assert response.status_code == 200
        assert response.json()["received"] == 0

    async def test_drain_delivers_queued_events(
        self, client: AsyncClient, source: InMemoryEventSource, sink: RecordingSink
    ) -> None:
        source.push(InboundMessage(message_id="m1", body=_incident()))
        response = await client.post("/v1/inbound/drain")

        assert response.status_code == 200
        assert response.json()["delivered"] == 1
        assert len(sink.envelopes) == 1

    async def test_drain_reports_duplicates(
        self, client: AsyncClient, source: InMemoryEventSource, sink: RecordingSink
    ) -> None:
        source.push(InboundMessage(message_id="m1", body=_incident()))
        await client.post("/v1/inbound/drain")
        source.push(InboundMessage(message_id="m2", body=_incident()))
        response = await client.post("/v1/inbound/drain")

        assert response.json()["duplicates"] == 1
        assert len(sink.envelopes) == 1


class TestReplay:
    async def test_replay_pushes_an_event_through(
        self, client: AsyncClient, sink: RecordingSink
    ) -> None:
        response = await client.post(
            "/v1/inbound/replay", json={"event": _incident(), "message_id": "dlq-1"}
        )
        assert response.status_code == 202
        assert response.json()["delivered"] == 1
        assert sink.envelopes[0].payload["number"] == "INC0012345"

    async def test_replay_works_without_an_in_memory_source(
        self, sink: RecordingSink
    ) -> None:
        """Replay must not depend on the source being fake.

        In production the source is SQS, which has no way to accept an
        injected message — so replay bypasses the source entirely.
        """

        class _OpaqueSource:
            async def poll(self, *, max_messages: int = 10) -> list[InboundMessage]:
                return []

            async def ack(self, message: InboundMessage) -> None:
                raise AssertionError("replay must not ack a message it never polled")

        app: FastAPI = create_app(
            settings=Settings(tenant="acme", connection_id="snow-prod"),
            source=_OpaqueSource(),
            seen=InMemorySeenStore(),
            sink=sink,
        )
        from httpx import ASGITransport

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post("/v1/inbound/replay", json={"event": _incident()})

        assert response.status_code == 202
        assert response.json()["delivered"] == 1

    async def test_replay_of_an_already_seen_event_is_a_duplicate(
        self, client: AsyncClient, source: InMemoryEventSource, sink: RecordingSink
    ) -> None:
        source.push(InboundMessage(message_id="m1", body=_incident()))
        await client.post("/v1/inbound/drain")

        response = await client.post("/v1/inbound/replay", json={"event": _incident()})
        assert response.json()["duplicates"] == 1
        assert len(sink.envelopes) == 1

    async def test_empty_event_is_skipped(self, client: AsyncClient) -> None:
        response = await client.post("/v1/inbound/replay", json={"event": {}})
        assert response.json()["skipped"] == 1


class TestNoPublicReceiver:
    async def test_no_public_receiver_exists(self, app: FastAPI) -> None:
        """Vendor traffic terminates in the client's account, not here."""
        paths = {route.path for route in app.routes}  # type: ignore[attr-defined]
        assert paths >= {
            "/v1/inbound/health",
            "/v1/inbound/drain",
            "/v1/inbound/replay",
        }
        # Nothing that looks like a vendor-facing webhook endpoint.
        assert not any("webhook" in p or "servicenow" in p for p in paths)

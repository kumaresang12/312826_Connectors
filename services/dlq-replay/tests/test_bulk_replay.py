"""Phase B \u2014 DLQ bulk replay (docs/web-console/web-console-api-plan.md \u00a75)."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from dlq_replay import DLQEntry, InMemoryDLQStore

from conftest import make_request, make_result  # type: ignore[import-not-found]


@pytest.mark.asyncio
async def test_bulk_replay_by_ids_replays_each_entry(
    client: AsyncClient,
    store: InMemoryDLQStore,
) -> None:
    # Seed three DLQ entries with distinct ids.
    for i in range(3):
        req = make_request(run_id=f"run-{i}")
        res = make_result(req)
        entry = DLQEntry(
            id=f"salesforce-orders:run-{i}",
            tenant=req.tenant,
            connector=req.connector,
            capability=req.capability,
            request=req,
            result=res,
        )
        await store.put(entry)

    resp = await client.post(
        "/v1/dlq:replay",
        json={
            "ids": [
                "salesforce-orders:run-0",
                "salesforce-orders:run-1",
                "salesforce-orders:run-2",
            ]
        },
    )
    assert resp.status_code == 200
    outcome = resp.json()
    assert outcome["requested"] == 3
    assert outcome["replayed"] == 3
    assert outcome["skipped"] == 0
    assert len(outcome["replay_run_ids"]) == 3


@pytest.mark.asyncio
async def test_bulk_replay_by_filter_respects_limit(
    client: AsyncClient,
    store: InMemoryDLQStore,
) -> None:
    for i in range(5):
        req = make_request(run_id=f"filter-{i}")
        res = make_result(req)
        await store.put(
            DLQEntry(
                id=f"salesforce-orders:filter-{i}",
                tenant=req.tenant,
                connector=req.connector,
                capability=req.capability,
                request=req,
                result=res,
            )
        )
    resp = await client.post(
        "/v1/dlq:replay",
        json={"tenant": "acme", "limit": 2},
    )
    assert resp.status_code == 200
    outcome = resp.json()
    assert outcome["requested"] == 2
    assert outcome["replayed"] == 2


@pytest.mark.asyncio
async def test_bulk_replay_refuses_mixed_selectors(client: AsyncClient) -> None:
    resp = await client.post(
        "/v1/dlq:replay",
        json={"ids": ["foo:bar"], "tenant": "acme"},
    )
    assert resp.status_code == 400
    assert "ids" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_bulk_replay_events_endpoint_streams(
    client: AsyncClient,
) -> None:
    """SSE stream returns at least one frame promptly.

    The server emits a snapshot every second for up to 300 seconds. We
    consume the first frame with a short read timeout and drop the
    connection so the loop exits its next ``is_disconnected`` check
    without waiting the full duration.
    """
    async with client.stream(
        "GET",
        "/v1/dlq:replay/events",
        params={"max_frames": 1, "poll_interval_seconds": 0.05},
        timeout=5.0,
    ) as resp:
        assert resp.status_code == 200
        first_frame = b""
        async for chunk in resp.aiter_bytes():
            first_frame += chunk
            if b"\n\n" in first_frame:
                break
        assert first_frame.startswith(b"data: ")
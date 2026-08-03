"""In-memory DLQ semantics."""

from __future__ import annotations

import pytest
from northbound_webhooks import InMemoryDeadLetterSink
from northbound_webhooks.models import DeliveryRecord, DeliveryStatus


def _record(event_id: str) -> DeliveryRecord:
    return DeliveryRecord(
        subscription_id="sub_1",
        event_id=event_id,
        status=DeliveryStatus.DEAD_LETTERED,
    )


class TestInMemoryDeadLetterSink:
    def test_capacity_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="capacity must be positive"):
            InMemoryDeadLetterSink(capacity=0)

    @pytest.mark.asyncio
    async def test_push_and_list(self) -> None:
        sink = InMemoryDeadLetterSink(capacity=10)
        await sink.push(_record("e1"))
        await sink.push(_record("e2"))
        assert [r.event_id for r in await sink.list_all()] == ["e1", "e2"]

    @pytest.mark.asyncio
    async def test_bounded_drops_oldest(self) -> None:
        sink = InMemoryDeadLetterSink(capacity=3)
        for i in range(5):
            await sink.push(_record(f"e{i}"))
        remaining = await sink.list_all()
        # Oldest two ("e0", "e1") dropped; newest three retained.
        assert [r.event_id for r in remaining] == ["e2", "e3", "e4"]

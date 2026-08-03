"""Unit tests for the inbound intake loop.

Everything runs against the in-memory source, seen-store, and sink, so no
test touches AWS. The tests that matter most are the ones asserting what
happens when something *fails* — the ordering of deliver/remember/ack is
the only thing standing between this service and silent data loss.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from cf_core.events import EventEnvelope
from southbound_events.dedup import InMemorySeenStore, dedup_key
from southbound_events.intake import EventIntake, IntakeResult, occurred_at_of
from southbound_events.models import InboundMessage, unwrap_detail
from southbound_events.sinks import RecordingSink
from southbound_events.source import InMemoryEventSource, SqsEventSource

_TENANT = "acme"
_CONNECTION = "snow-prod"


def _incident(
    sys_id: str = "abc123",
    *,
    updated: str = "2026-07-26 08:15:00",
    **extra: Any,
) -> dict[str, Any]:
    event = {
        "table": "incident",
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "operation": "insert",
        "number": "INC0012345",
        "priority": "2",
        "short_description": "Payment gateway timing out",
    }
    event.update(extra)
    return event


def _alert(sys_id: str = "alert-1", *, updated: str = "2026-07-26 08:20:00") -> dict[str, Any]:
    return {
        "table": "em_alert",
        "sys_id": sys_id,
        "sys_updated_on": updated,
        "operation": "insert",
        "severity": "1",
        "description": "Node unreachable",
    }


def _eventbridge(detail: dict[str, Any]) -> dict[str, Any]:
    """Wrap a payload the way EventBridge delivers it into SQS."""
    return {
        "version": "0",
        "id": "6a7e8feb-b491-4cf7-a9f1-bf3703467718",
        "detail-type": "servicenow.event",
        "source": "cf.servicenow",
        "account": "111122223333",
        "time": "2026-07-26T08:15:02Z",
        "region": "eu-west-2",
        "resources": [],
        "detail": detail,
    }


def _message(body: dict[str, Any], *, message_id: str = "m1") -> InboundMessage:
    return InboundMessage(message_id=message_id, receipt_handle=f"rh-{message_id}", body=body)


def make_intake(
    *,
    messages: list[InboundMessage] | None = None,
    sink: Any | None = None,
    seen: Any | None = None,
) -> tuple[EventIntake, InMemoryEventSource, Any, Any]:
    source = InMemoryEventSource(messages)
    sink = sink if sink is not None else RecordingSink()
    seen = seen if seen is not None else InMemorySeenStore()
    intake = EventIntake(
        source=source,
        seen=seen,
        sink=sink,
        tenant=_TENANT,
        connection_id=_CONNECTION,
    )
    return intake, source, sink, seen


# ---------------------------------------------------------------------------
# Unwrapping
# ---------------------------------------------------------------------------


class TestUnwrap:
    async def test_peels_the_eventbridge_envelope(self) -> None:
        assert unwrap_detail(_eventbridge(_incident())) == _incident()

    async def test_passes_a_bare_payload_through(self) -> None:
        """A replay harness can put a raw event on the queue."""
        assert unwrap_detail(_incident()) == _incident()

    async def test_does_not_mistake_a_detail_field_for_the_wrapper(self) -> None:
        """A record with its own `detail` column must survive intact."""
        payload = _incident(detail={"note": "not an eventbridge wrapper"})
        assert unwrap_detail(payload) == payload


# ---------------------------------------------------------------------------
# Dedup keys
# ---------------------------------------------------------------------------


class TestDedupKey:
    async def test_key_is_stable_for_the_same_record_version(self) -> None:
        assert dedup_key(_TENANT, _incident()) == dedup_key(_TENANT, _incident())

    async def test_key_changes_when_the_record_is_updated(self) -> None:
        """A genuine update must not be mistaken for a duplicate."""
        first = dedup_key(_TENANT, _incident(updated="2026-07-26 08:15:00"))
        later = dedup_key(_TENANT, _incident(updated="2026-07-26 09:30:00"))
        assert first != later

    async def test_key_is_tenant_scoped(self) -> None:
        """Two instances can issue the same sys_id."""
        assert dedup_key("acme", _incident()) != dedup_key("beta", _incident())

    async def test_key_reads_through_the_eventbridge_wrapper(self) -> None:
        assert dedup_key(_TENANT, _eventbridge(_incident())) == dedup_key(
            _TENANT, _incident()
        )


# ---------------------------------------------------------------------------
# Envelope construction
# ---------------------------------------------------------------------------


class TestEnvelope:
    async def test_envelope_carries_provenance_and_payload(self) -> None:
        intake, *_ = make_intake()
        envelope = intake.to_envelope(_message(_eventbridge(_incident())))

        assert isinstance(envelope, EventEnvelope)
        assert envelope.type == "cf.event.v1"
        assert envelope.tenant_id == _TENANT
        assert envelope.connection_id == _CONNECTION
        assert envelope.connector == "servicenow"
        assert envelope.capability == "ingest_events"
        assert envelope.payload["number"] == "INC0012345"
        assert envelope.idempotency_key == dedup_key(_TENANT, _incident())

    async def test_occurred_at_is_the_source_time_not_receipt_time(self) -> None:
        intake, *_ = make_intake()
        envelope = intake.to_envelope(_message(_incident()))
        assert envelope.occurred_at.isoformat() == "2026-07-26T08:15:00+00:00"

    async def test_partition_key_keeps_a_connection_together(self) -> None:
        intake, *_ = make_intake()
        envelope = intake.to_envelope(_message(_incident()))
        assert envelope.partition_key == f"{_TENANT}:{_CONNECTION}"

    async def test_unparseable_timestamp_falls_back_to_now(self) -> None:
        stamped = occurred_at_of({"sys_updated_on": "not-a-date"})
        assert stamped.tzinfo is not None

    async def test_iso_timestamps_are_accepted(self) -> None:
        """Event Management can emit ISO rather than SNOW's format."""
        stamped = occurred_at_of({"sys_updated_on": "2026-07-26T08:15:00+00:00"})
        assert stamped.isoformat() == "2026-07-26T08:15:00+00:00"


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


class TestIntake:
    async def test_delivers_incidents_and_alerts(self) -> None:
        intake, source, sink, _ = make_intake(
            messages=[
                _message(_eventbridge(_incident()), message_id="m1"),
                _message(_eventbridge(_alert()), message_id="m2"),
            ]
        )
        result = await intake.run_once()

        assert result == IntakeResult(received=2, delivered=2)
        assert len(sink.envelopes) == 2
        assert source.acked == ["m1", "m2"]

    async def test_empty_poll_is_a_no_op(self) -> None:
        intake, _, sink, _ = make_intake()
        assert await intake.run_once() == IntakeResult()
        assert sink.envelopes == []

    async def test_a_redelivered_event_is_delivered_once(self) -> None:
        same = _eventbridge(_incident())
        intake, source, sink, _ = make_intake(
            messages=[
                _message(same, message_id="m1"),
                # Same event, different SQS message — a redelivery.
                _message(same, message_id="m2"),
            ]
        )
        result = await intake.run_once()

        assert result.delivered == 1
        assert result.duplicates == 1
        assert len(sink.envelopes) == 1
        # Both are acked: the duplicate is handled, not left to loop.
        assert source.acked == ["m1", "m2"]

    async def test_dedup_survives_across_polls(self) -> None:
        seen = InMemorySeenStore()
        intake, source, sink, _ = make_intake(
            messages=[_message(_incident(), message_id="m1")], seen=seen
        )
        await intake.run_once()
        source.push(_message(_incident(), message_id="m2"))
        result = await intake.run_once()

        assert result.duplicates == 1
        assert len(sink.envelopes) == 1

    async def test_an_updated_record_is_not_deduped(self) -> None:
        intake, _, sink, _ = make_intake(
            messages=[
                _message(_incident(updated="2026-07-26 08:15:00"), message_id="m1"),
                _message(_incident(updated="2026-07-26 09:30:00"), message_id="m2"),
            ]
        )
        result = await intake.run_once()
        assert result.delivered == 2
        assert len(sink.envelopes) == 2

    async def test_an_empty_payload_is_skipped_and_acked(self) -> None:
        intake, source, sink, _ = make_intake(messages=[_message({}, message_id="m1")])
        result = await intake.run_once()

        assert result.skipped == 1
        assert sink.envelopes == []
        assert source.acked == ["m1"]


# ---------------------------------------------------------------------------
# Failure handling — the part that protects against data loss
# ---------------------------------------------------------------------------


class _FailingSink:
    """Fails the first N calls, then succeeds."""

    def __init__(self, failures: int = 1) -> None:
        self.remaining = failures
        self.envelopes: list[EventEnvelope] = []

    async def __call__(self, envelope: EventEnvelope) -> None:
        if self.remaining > 0:
            self.remaining -= 1
            raise RuntimeError("bus unavailable")
        self.envelopes.append(envelope)


class TestFailureHandling:
    async def test_a_failed_event_is_not_acked(self) -> None:
        """Unacked is what makes the queue redeliver it."""
        intake, source, _sink, _ = make_intake(
            messages=[_message(_incident(), message_id="m1")],
            sink=_FailingSink(failures=1),
        )
        result = await intake.run_once()

        assert result.failed == 1
        assert result.delivered == 0
        assert source.acked == []

    async def test_a_failed_event_is_not_remembered(self) -> None:
        """Remembering a failure would suppress its own retry — silent loss."""
        sink = _FailingSink(failures=1)
        seen = InMemorySeenStore()
        intake, source, _, _ = make_intake(
            messages=[_message(_incident(), message_id="m1")], sink=sink, seen=seen
        )
        await intake.run_once()
        assert await seen.seen(dedup_key(_TENANT, _incident())) is False

        # The redelivery now succeeds and is delivered, not deduped away.
        source.push(_message(_incident(), message_id="m2"))
        result = await intake.run_once()
        assert result.delivered == 1
        assert len(sink.envelopes) == 1

    async def test_one_bad_event_does_not_block_the_rest_of_the_batch(self) -> None:
        intake, source, _sink, _ = make_intake(
            messages=[
                _message(_incident("bad"), message_id="m1"),
                _message(_incident("good"), message_id="m2"),
            ],
            sink=_FailingSink(failures=1),
        )
        result = await intake.run_once()

        assert result.failed == 1
        assert result.delivered == 1
        # Only the good one was settled; the failure stays on the queue.
        assert source.acked == ["m2"]


# ---------------------------------------------------------------------------
# Manual replay
# ---------------------------------------------------------------------------


class TestReplay:
    async def test_replay_delivers_without_acking(self) -> None:
        intake, source, sink, _ = make_intake()
        outcome = await intake.ingest_one(_message(_incident()), ack=False)

        assert outcome == "delivered"
        assert len(sink.envelopes) == 1
        assert source.acked == []

    async def test_replay_still_dedupes(self) -> None:
        """Re-driving an already-processed event must not double-apply it."""
        intake, _, sink, _ = make_intake(messages=[_message(_incident())])
        await intake.run_once()
        outcome = await intake.ingest_one(_message(_incident()), ack=False)

        assert outcome == "duplicate"
        assert len(sink.envelopes) == 1


# ---------------------------------------------------------------------------
# Batched draining
# ---------------------------------------------------------------------------


class TestRun:
    async def test_run_drains_multiple_batches_then_stops_when_idle(self) -> None:
        messages = [_message(_incident(f"i{n}"), message_id=f"m{n}") for n in range(25)]
        intake, _, sink, _ = make_intake(messages=messages)

        total = await intake.run(max_batches=5, max_messages=10)

        assert total.received == 25
        assert total.delivered == 25
        assert len(sink.envelopes) == 25

    async def test_run_respects_the_batch_ceiling(self) -> None:
        messages = [_message(_incident(f"i{n}"), message_id=f"m{n}") for n in range(25)]
        intake, source, _, _ = make_intake(messages=messages)

        total = await intake.run(max_batches=1, max_messages=10)

        assert total.received == 10
        assert len(source) == 15


# ---------------------------------------------------------------------------
# SQS source (driven with a fake boto3 client — no AWS)
# ---------------------------------------------------------------------------


class _FakeSqsClient:
    def __init__(self, bodies: list[str]) -> None:
        self._bodies = bodies
        self.deleted: list[str] = []

    def receive_message(self, **kwargs: Any) -> dict[str, Any]:
        limit = kwargs.get("MaxNumberOfMessages", 10)
        batch = self._bodies[:limit]
        self._bodies = self._bodies[limit:]
        return {
            "Messages": [
                {"MessageId": f"sqs-{i}", "ReceiptHandle": f"rh-{i}", "Body": body}
                for i, body in enumerate(batch)
            ]
        }

    def delete_message(self, **kwargs: Any) -> dict[str, Any]:
        self.deleted.append(kwargs["ReceiptHandle"])
        return {}


class TestSqsSource:
    async def test_decodes_and_acks_messages(self) -> None:
        client = _FakeSqsClient([json.dumps(_eventbridge(_incident()))])
        source = SqsEventSource(
            queue_url="https://sqs.eu-west-2.amazonaws.com/1/q",
            region="eu-west-2",
            client=client,
        )
        messages = await source.poll()

        assert len(messages) == 1
        assert messages[0].body["detail"]["number"] == "INC0012345"

        await source.ack(messages[0])
        assert client.deleted == ["rh-0"]

    async def test_undecodable_body_is_left_on_the_queue(self) -> None:
        """A malformed producer should surface in the DLQ, not vanish here."""
        client = _FakeSqsClient(["}}not json{{"])
        source = SqsEventSource(
            queue_url="https://sqs.eu-west-2.amazonaws.com/1/q",
            region="eu-west-2",
            client=client,
        )
        assert await source.poll() == []
        assert client.deleted == []

    async def test_queue_url_is_required(self) -> None:
        with pytest.raises(ValueError, match="queue_url"):
            SqsEventSource(queue_url="", region="eu-west-2")

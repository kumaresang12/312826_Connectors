"""EventEnvelope contract tests.

Round-trip, versioned tag, and partition-key derivation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from cf_core.events import EVENT_ENVELOPE_TYPE_V1, EventEnvelope
from northbound_events import tenant_events_topic
from pydantic import ValidationError


def _envelope(**overrides: object) -> EventEnvelope:
    defaults: dict[str, object] = {
        "tenant_id": "acme",
        "connection_id": "conn-1",
        "connector": "stripe",
        "capability": "charges.list",
        "occurred_at": datetime(2025, 1, 1, tzinfo=UTC),
        "sequence": 7,
        "payload": {"amount": 4200},
        "trace_id": "trace-abc",
        "idempotency_key": "op-42",
    }
    defaults.update(overrides)
    return EventEnvelope(**defaults)


def test_default_type_is_v1() -> None:
    env = _envelope()
    assert env.type == EVENT_ENVELOPE_TYPE_V1 == "cf.event.v1"


def test_id_is_generated_when_absent() -> None:
    a = _envelope()
    b = _envelope()
    # UUIDs — unique per envelope.
    assert a.id != b.id
    assert len(a.id) >= 32


def test_json_round_trip() -> None:
    env = _envelope()
    wire = env.model_dump_json()
    decoded = EventEnvelope.model_validate_json(wire)
    assert decoded == env


def test_json_round_trip_via_dict() -> None:
    """Same as above but through ``model_dump(mode='json')`` — the path
    the Kafka encoder actually takes."""
    env = _envelope()
    dumped = env.model_dump(mode="json")
    # Datetime must round-trip as ISO 8601 string, not a datetime.
    assert isinstance(dumped["occurred_at"], str)
    decoded = EventEnvelope.model_validate(json.loads(json.dumps(dumped)))
    assert decoded == env


def test_partition_key_groups_by_tenant_and_connection() -> None:
    a = _envelope(connection_id="conn-1")
    b = _envelope(connection_id="conn-1")
    c = _envelope(connection_id="conn-2")
    assert a.partition_key == b.partition_key
    assert a.partition_key != c.partition_key
    assert a.partition_key == "acme:conn-1"


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        _envelope(occurred_at=datetime(2025, 1, 1))  # no tzinfo


def test_non_utc_datetime_normalised_to_utc() -> None:
    from datetime import timedelta, timezone

    est = timezone(timedelta(hours=-5))
    env = _envelope(occurred_at=datetime(2025, 1, 1, 12, 0, tzinfo=est))
    assert env.occurred_at.tzinfo == UTC
    # 12:00 EST == 17:00 UTC.
    assert env.occurred_at.hour == 17


def test_sequence_must_be_non_negative() -> None:
    with pytest.raises(ValidationError):
        _envelope(sequence=-1)


def test_tenant_id_pattern_enforced() -> None:
    with pytest.raises(ValidationError):
        _envelope(tenant_id="Bad Tenant!")


def test_unknown_type_tag_rejected() -> None:
    """A v2 envelope must not silently validate as v1."""
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(
            {
                "type": "cf.event.v2",
                "tenant_id": "acme",
                "connection_id": "c",
                "connector": "stripe",
                "capability": "x",
            }
        )


def test_tenant_events_topic_is_scoped_by_tenant() -> None:
    """ACL boundary: tenant is the outermost scope in the topic name.

    Kept here (not in ``test_in_memory_bus.py``) because that module has
    a module-level ``asyncio`` mark, and this is a synchronous test.
    """
    assert tenant_events_topic("acme", "stripe") == "cf.events.acme.stripe"
    assert tenant_events_topic("globex", "stripe") == "cf.events.globex.stripe"

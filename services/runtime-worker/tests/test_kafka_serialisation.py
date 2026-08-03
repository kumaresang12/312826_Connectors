"""Serialisation and topic-naming tests for the Kafka backbone.

These run without ``aiokafka`` installed \u2014 they exercise only pure
Python code paths (``encode_request``, ``decode_request``, topic
helpers) so the wire format is pinned even in the base install.

The ``KafkaSource`` / ``KafkaSink`` integration tests live in
``test_kafka_bus.py`` and skip when ``aiokafka`` is missing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from runtime_worker import RunRequest, RunResult
from runtime_worker.kafka import (
    TOPIC_DLQ_PREFIX,
    TOPIC_RESULTS_PREFIX,
    TOPIC_RUNS_PREFIX,
    decode_request,
    dlq_topic,
    encode_dlq,
    encode_request,
    encode_result,
    results_topic,
    runs_topic,
)


def _req(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "echo",
        "connector_version": "0.1.0",
        "capability": "run",
        "config_values": {},
        "secret_refs": {},
        "input": {"query": "hello"},
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Topic naming
# ---------------------------------------------------------------------------


def test_topic_naming_uses_documented_prefixes() -> None:
    assert runs_topic("salesforce") == f"{TOPIC_RUNS_PREFIX}salesforce"
    assert results_topic("salesforce") == f"{TOPIC_RESULTS_PREFIX}salesforce"
    assert dlq_topic("salesforce") == f"{TOPIC_DLQ_PREFIX}salesforce"
    # Regression guard: prefixes are dot-terminated.
    assert TOPIC_RUNS_PREFIX.endswith(".")
    assert TOPIC_RESULTS_PREFIX.endswith(".")
    assert TOPIC_DLQ_PREFIX.endswith(".")


# ---------------------------------------------------------------------------
# RunRequest round-trip
# ---------------------------------------------------------------------------


def test_encode_decode_request_roundtrips() -> None:
    original = _req(input={"n": 42, "flag": True, "tags": ["a", "b"]})
    payload = encode_request(original)
    assert isinstance(payload, bytes)
    round_tripped = decode_request(payload)
    # Datetime survives via ISO 8601 (mode="json").
    assert round_tripped.run_id == original.run_id
    assert round_tripped.tenant == original.tenant
    assert round_tripped.input == original.input
    assert round_tripped.deadline == original.deadline
    assert round_tripped.attempt == original.attempt


def test_decode_request_rejects_malformed_json() -> None:
    with pytest.raises(ValueError):
        decode_request(b"not-json")


def test_decode_request_rejects_missing_required_fields() -> None:
    # Valid JSON but missing tenant + connector \u2014 pydantic must reject.
    with pytest.raises(ValidationError):
        decode_request(b'{"run_id": "r1"}')


# ---------------------------------------------------------------------------
# RunResult + DLQ envelope
# ---------------------------------------------------------------------------


def test_encode_result_yields_json_bytes() -> None:
    result = RunResult(
        run_id="r1",
        tenant="acme",
        connector="echo",
        capability="run",
        status="ok",
        records=[{"k": "v"}],
    )
    import json

    payload = encode_result(result)
    parsed = json.loads(payload.decode("utf-8"))
    assert parsed["status"] == "ok"
    assert parsed["records"] == [{"k": "v"}]


def test_encode_dlq_carries_both_request_and_result() -> None:
    import json

    request = _req()
    result = RunResult(
        run_id=request.run_id,
        tenant=request.tenant,
        connector=request.connector,
        capability=request.capability,
        status="terminal_error",
        error_type="AuthError",
        error_message="bad creds",
    )
    payload = encode_dlq(request, result)
    parsed = json.loads(payload.decode("utf-8"))
    assert set(parsed.keys()) == {"request", "result"}
    assert parsed["request"]["run_id"] == request.run_id
    assert parsed["result"]["error_type"] == "AuthError"

"""Integration-style tests for ``KafkaSource`` / ``KafkaSink``.

These do NOT spin up a real Kafka broker \u2014 they monkeypatch aiokafka's
``AIOKafkaConsumer`` and ``AIOKafkaProducer`` with in-memory fakes that
mimic the parts of the API our source/sink call. That's enough to
verify:

- The source subscribes to the right topics and yields decoded
  ``RunRequest`` objects.
- Malformed messages are logged, committed (skipped) and don't crash
  the stream.
- The sink sends results to ``cf.results.{connector}`` and DLQ entries
  to ``cf.dlq.{connector}`` with the run_id as the message key.
- ``close()`` stops the underlying client cleanly.

Skipped when ``aiokafka`` isn't installed \u2014 the pure serialisation
suite (``test_kafka_serialisation.py``) is the always-on floor.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from runtime_worker import RunRequest, RunResult

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("aiokafka") is None,
    reason="runtime-worker[kafka] extra not installed",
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
        "input": {},
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Fake aiokafka clients \u2014 only the surface our code uses.
# ---------------------------------------------------------------------------


class _FakeMessage:
    def __init__(self, topic: str, partition: int, offset: int, value: bytes) -> None:
        self.topic = topic
        self.partition = partition
        self.offset = offset
        self.value = value


class _FakeConsumer:
    def __init__(self, *topics: str, **_kw: Any) -> None:
        self.topics = topics
        self.started = False
        self.stopped = False
        self.committed = 0
        self._queue: list[_FakeMessage] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def commit(self) -> None:
        self.committed += 1

    def push(self, msg: _FakeMessage) -> None:
        """Test hook: enqueue a message to be delivered next."""
        self._queue.append(msg)

    def __aiter__(self) -> _FakeConsumer:
        return self

    async def __anext__(self) -> _FakeMessage:
        if not self._queue:
            raise StopAsyncIteration
        return self._queue.pop(0)


class _FakeProducer:
    def __init__(self, **_kw: Any) -> None:
        self.started = False
        self.stopped = False
        self.sent: list[tuple[str, bytes, bytes]] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def send_and_wait(self, topic: str, value: bytes, key: bytes) -> None:
        self.sent.append((topic, value, key))


# ---------------------------------------------------------------------------
# KafkaSource
# ---------------------------------------------------------------------------


async def test_kafka_source_yields_decoded_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    from runtime_worker import kafka as kmod

    fake = _FakeConsumer("cf.runs.echo")
    monkeypatch.setattr("aiokafka.AIOKafkaConsumer", lambda *a, **kw: fake)

    source = kmod.KafkaSource(
        bootstrap_servers="localhost:9092",
        group_id="test-group",
        connectors=["echo"],
    )

    # Pre-load the fake with two encoded requests.
    r1, r2 = _req(run_id="run-a"), _req(run_id="run-b")
    fake.push(_FakeMessage("cf.runs.echo", 0, 0, kmod.encode_request(r1)))
    fake.push(_FakeMessage("cf.runs.echo", 0, 1, kmod.encode_request(r2)))

    seen: list[str] = []
    async for req in source.stream():
        seen.append(req.run_id)

    assert seen == ["run-a", "run-b"]
    # One commit per yielded record.
    assert fake.committed == 2
    await source.close()
    assert fake.stopped


async def test_kafka_source_skips_and_commits_malformed_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from runtime_worker import kafka as kmod

    fake = _FakeConsumer("cf.runs.echo")
    monkeypatch.setattr("aiokafka.AIOKafkaConsumer", lambda *a, **kw: fake)

    source = kmod.KafkaSource(
        bootstrap_servers="localhost:9092",
        group_id="test-group",
        connectors=["echo"],
    )

    good = _req(run_id="run-good")
    fake.push(_FakeMessage("cf.runs.echo", 0, 0, b"not-json"))
    fake.push(_FakeMessage("cf.runs.echo", 0, 1, kmod.encode_request(good)))

    seen: list[str] = []
    async for req in source.stream():
        seen.append(req.run_id)

    assert seen == ["run-good"]
    # Malformed message got committed (skipped) plus the good one committed
    # after yielding \u2014 total two commits.
    assert fake.committed == 2
    await source.close()


def test_kafka_source_rejects_empty_connector_list() -> None:
    from runtime_worker import kafka as kmod

    with pytest.raises(ValueError):
        kmod.KafkaSource(
            bootstrap_servers="localhost:9092",
            group_id="test-group",
            connectors=[],
        )


# ---------------------------------------------------------------------------
# KafkaSink
# ---------------------------------------------------------------------------


async def test_kafka_sink_emits_result_to_results_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from runtime_worker import kafka as kmod

    fake = _FakeProducer()
    monkeypatch.setattr("aiokafka.AIOKafkaProducer", lambda **kw: fake)

    sink = kmod.KafkaSink(bootstrap_servers="localhost:9092")
    result = RunResult(
        run_id="run-1",
        tenant="acme",
        connector="echo",
        capability="run",
        status="ok",
    )
    await sink.emit_result(result)

    assert fake.started
    assert len(fake.sent) == 1
    topic, value, key = fake.sent[0]
    assert topic == "cf.results.echo"
    assert key == b"run-1"
    # Payload is JSON with the encoded result.
    import json

    parsed = json.loads(value.decode("utf-8"))
    assert parsed["status"] == "ok"

    await sink.close()
    assert fake.stopped


async def test_kafka_sink_emits_dlq_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    from runtime_worker import kafka as kmod

    fake = _FakeProducer()
    monkeypatch.setattr("aiokafka.AIOKafkaProducer", lambda **kw: fake)

    sink = kmod.KafkaSink(bootstrap_servers="localhost:9092")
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
    await sink.emit_dlq(request, result)

    assert len(fake.sent) == 1
    topic, value, key = fake.sent[0]
    assert topic == "cf.dlq.echo"
    assert key == request.run_id.encode("utf-8")

    import json

    parsed = json.loads(value.decode("utf-8"))
    assert set(parsed.keys()) == {"request", "result"}
    assert parsed["result"]["error_type"] == "AuthError"

    await sink.close()

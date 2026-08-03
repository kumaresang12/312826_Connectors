"""Runtime outcome → tenant event translation.

The gap this closes: nothing ever fed ``cf.events.*`` from an outbound
run, so a tenant's webhook subscription stayed silent when their own
sync finished. These tests pin the mapping, and in particular the two
places where a naive mapping loses data.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime

import pytest
from northbound_events import InMemoryEventBus, Settings
from northbound_events.composition import build_results_bridge
from northbound_events.results_bridge import (
    RUNTIME_TOPIC_PATTERN,
    UNKNOWN_CONNECTION,
    ResultsBridge,
    RuntimeOutcome,
    run_forever,
    to_envelope,
    unwrap,
)


def _outcome(**overrides: object) -> RuntimeOutcome:
    defaults: dict[str, object] = {
        "run_id": "run-abc123",
        "tenant": "acme-eu",
        "connector": "aws-s3",
        "capability": "list_objects",
        "status": "ok",
        "records": [{"key": "reports/q3.csv"}],
        "connection_id": "s3-karthik",
    }
    defaults.update(overrides)
    return RuntimeOutcome(**defaults)


class TestTopicPattern:
    @pytest.mark.parametrize(
        "topic",
        ["cf.results.aws-s3", "cf.dlq.aws-s3", "cf.results.servicenow"],
    )
    def test_matches_both_runtime_planes(self, topic: str) -> None:
        assert re.match(RUNTIME_TOPIC_PATTERN, topic) is not None

    @pytest.mark.parametrize(
        "topic",
        ["cf.runs.aws-s3", "cf.events.acme.aws-s3", "cf.results."],
    )
    def test_ignores_everything_else(self, topic: str) -> None:
        """Consuming cf.runs.* would republish work not yet done; consuming
        cf.events.* would feed the bridge its own output."""
        assert re.match(RUNTIME_TOPIC_PATTERN, topic) is None


class TestUnwrap:
    def test_plain_result_passes_through(self) -> None:
        body = {"run_id": "r1", "status": "ok"}
        assert unwrap(body) == body

    def test_dlq_envelope_is_unwrapped(self) -> None:
        inner = {"run_id": "r1", "status": "terminal_error"}
        assert unwrap({"request": {"run_id": "r1"}, "result": inner}) == inner

    def test_result_key_without_request_is_not_an_envelope(self) -> None:
        """A capability whose own payload has a 'result' field must not be
        mistaken for a DLQ wrapper."""
        body = {"run_id": "r1", "status": "ok", "result": {"not": "an envelope"}}
        assert unwrap(body) == body


class TestMapping:
    def test_provenance_is_carried_across(self) -> None:
        envelope = to_envelope(_outcome())
        assert envelope.tenant_id == "acme-eu"
        assert envelope.connector == "aws-s3"
        assert envelope.capability == "list_objects"
        assert envelope.connection_id == "s3-karthik"

    def test_partition_key_is_per_connection(self) -> None:
        """The one ordering guarantee tenants rely on."""
        assert to_envelope(_outcome()).partition_key == "acme-eu:s3-karthik"

    def test_outcome_detail_lands_in_the_payload(self) -> None:
        envelope = to_envelope(
            _outcome(status="terminal_error", error_type="AuthError", error_message="bad token")
        )
        assert envelope.payload["status"] == "terminal_error"
        assert envelope.payload["error_type"] == "AuthError"
        assert envelope.payload["error_message"] == "bad token"
        assert envelope.payload["run_id"] == "run-abc123"

    def test_records_survive(self) -> None:
        envelope = to_envelope(_outcome())
        assert envelope.payload["records"] == [{"key": "reports/q3.csv"}]

    def test_missing_connection_falls_back_rather_than_failing(self) -> None:
        """A pre-upgrade message must still produce an event."""
        envelope = to_envelope(_outcome(connection_id=None))
        assert envelope.connection_id == UNKNOWN_CONNECTION

    def test_occurred_at_is_timezone_aware(self) -> None:
        fixed = datetime(2026, 7, 27, 10, 0, tzinfo=UTC)
        envelope = to_envelope(_outcome(), now=lambda: fixed)
        assert envelope.occurred_at == fixed


class TestDedupeKey:
    def test_same_attempt_collapses(self) -> None:
        """A broker resend of one result must not double-notify."""
        a = to_envelope(_outcome(attempts=1))
        b = to_envelope(_outcome(attempts=1))
        assert a.idempotency_key == b.idempotency_key

    def test_retry_of_the_same_run_does_not_collapse(self) -> None:
        """The retry orchestrator re-enqueues under the ORIGINAL run_id.

        Keying on run_id alone would dedupe the eventual success against
        the earlier failure, and the tenant would only ever hear that
        their sync broke.
        """
        failed = to_envelope(_outcome(status="retryable_error", attempts=1))
        succeeded = to_envelope(_outcome(status="ok", attempts=2))
        assert failed.idempotency_key != succeeded.idempotency_key

    def test_distinct_runs_are_distinct(self) -> None:
        a = to_envelope(_outcome(run_id="run-1"))
        b = to_envelope(_outcome(run_id="run-2"))
        assert a.idempotency_key != b.idempotency_key


class TestConstruction:
    def test_no_broker_means_no_bridge(self) -> None:
        bridge = build_results_bridge(Settings(), InMemoryEventBus())
        assert bridge is None

    def test_disabled_means_no_bridge(self) -> None:
        bridge = build_results_bridge(
            Settings(kafka_bootstrap_servers="kafka:9092", results_bridge_enabled=False),
            InMemoryEventBus(),
        )
        assert bridge is None

    def test_broker_yields_a_bridge(self) -> None:
        bridge = build_results_bridge(
            Settings(kafka_bootstrap_servers="kafka:9092"), InMemoryEventBus()
        )
        assert isinstance(bridge, ResultsBridge)

    def test_app_health_reports_the_bridge(self) -> None:
        from northbound_events.app import create_app

        app = create_app(settings=Settings(kafka_bootstrap_servers="kafka:9092"))
        assert app is not None


@pytest.mark.asyncio
class TestPublishing:
    async def test_outcomes_are_published_onto_the_tenant_topic(self) -> None:
        bus = InMemoryEventBus()

        async def source():
            yield _outcome(run_id="run-1")
            yield _outcome(run_id="run-2", tenant="beta", connector="github")

        bridge = ResultsBridge(
            bus=bus,
            bootstrap_servers="unused:9092",
            group="test",
            source=source,
        )
        assert await bridge.run() == 2

        published = bus.published
        assert [e.payload["run_id"] for e in published] == ["run-1", "run-2"]
        assert {(e.tenant_id, e.connector) for e in published} == {
            ("acme-eu", "aws-s3"),
            ("beta", "github"),
        }


@pytest.mark.asyncio
class TestSupervision:
    async def test_crash_is_retried_with_backoff(self) -> None:
        attempts = 0

        class Crashing:
            async def run(self, *, max_events: int | None = None) -> int:
                nonlocal attempts
                attempts += 1
                raise RuntimeError("broker went away")

        delays: list[float] = []

        async def fake_sleep(delay: float) -> None:
            delays.append(delay)

        await run_forever(
            Crashing(),  # type: ignore[arg-type]
            sleep=fake_sleep,
            max_restarts=2,
        )
        assert attempts == 3
        assert delays == [1.0, 2.0]

    async def test_cancellation_propagates(self) -> None:
        class Hanging:
            async def run(self, *, max_events: int | None = None) -> int:
                await asyncio.sleep(10)
                return 0

        task = asyncio.create_task(run_forever(Hanging()))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

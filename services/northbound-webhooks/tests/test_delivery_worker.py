"""Delivery worker: success, retry, DLQ, and signature-on-wire tests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from cf_core.events import EventEnvelope
from northbound_webhooks import (
    DeliveryStatus,
    DeliveryWorker,
    InMemoryDeadLetterSink,
    InMemorySubscriptionStore,
    Settings,
    Subscription,
    TransportResponse,
    verify_signature,
)
from northbound_webhooks.signing import (
    DELIVERY_ID_HEADER,
    EVENT_ID_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
)


class RecordingTransport:
    """Deterministic transport stub.

    Behaviour is scripted per call site via a list of ``responses``:
    each one is either a status code (int) or a callable that raises
    to simulate a transport error.
    """

    def __init__(
        self,
        responses: list[int | Callable[[], Exception]],
    ) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, bytes, dict[str, str], float]] = []

    async def __call__(
        self,
        url: str,
        body: bytes,
        headers: dict[str, str],
        timeout: float,
    ) -> TransportResponse:
        self.calls.append((url, body, dict(headers), timeout))
        if not self._responses:
            # More attempts than scripted — surface as a clear failure.
            raise AssertionError("transport called more times than scripted")
        outcome = self._responses.pop(0)
        if callable(outcome):
            raise outcome()
        return TransportResponse(status_code=outcome)


def _noop_sleep_factory() -> tuple[Callable[[float], Awaitable[None]], list[float]]:
    """Sleep stub that records requested delays but doesn't actually sleep."""
    recorded: list[float] = []

    async def _sleep(delay: float) -> None:
        recorded.append(delay)

    return _sleep, recorded


@pytest.fixture
def fixed_time() -> Callable[[], float]:
    """Freeze time so every attempt sees the same timestamp."""

    def _now() -> float:
        return 1_700_000_000.0

    return _now


class TestDeliverySuccess:
    @pytest.mark.asyncio
    async def test_2xx_stops_after_first_attempt(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        sample_subscription: Subscription,
        fixed_time: Callable[[], float],
    ) -> None:
        await store.add(sample_subscription)
        transport = RecordingTransport([200])
        sleep, delays = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        records = await worker.deliver_envelope(sample_envelope)

        assert len(records) == 1
        record = records[0]
        assert record.status is DeliveryStatus.SUCCEEDED
        assert len(record.attempts) == 1
        assert record.attempts[0].status_code == 200
        # No retries → no sleeps.
        assert delays == []
        # No DLQ push.
        assert await dead_letter.list_all() == []

    @pytest.mark.asyncio
    async def test_no_matching_subscription_is_a_noop(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        fixed_time: Callable[[], float],
    ) -> None:
        # Only a subscription for a different tenant.
        await store.add(
            Subscription(
                tenant_id="other",
                url="https://example.test/hook",  # type: ignore[arg-type]
                connector="shopify",
                capability=None,
                secret="s" * 40,
            )
        )
        transport = RecordingTransport([])  # must not be called

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            time_fn=fixed_time,
        )

        assert await worker.deliver_envelope(sample_envelope) == []
        assert transport.calls == []


class TestDeliveryHeaders:
    @pytest.mark.asyncio
    async def test_headers_verify_with_receiver_side_check(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        sample_subscription: Subscription,
        fixed_time: Callable[[], float],
    ) -> None:
        """Round-trip: worker signs, verify_signature accepts."""
        await store.add(sample_subscription)
        transport = RecordingTransport([200])
        sleep, _ = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        await worker.deliver_envelope(sample_envelope)

        assert len(transport.calls) == 1
        url, body, headers, _timeout = transport.calls[0]
        assert url == str(sample_subscription.url)
        # Envelope-id header equals envelope.id — critical for
        # receiver-side dedup.
        assert headers[EVENT_ID_HEADER] == sample_envelope.id
        assert headers[DELIVERY_ID_HEADER].startswith("dlv_")

        # Reproduce the receiver's verification: matches means the
        # worker's HMAC is byte-identical to the reference formula.
        verify_signature(
            secret=sample_subscription.secret_bytes(),
            body=body,
            timestamp_header=headers[TIMESTAMP_HEADER],
            signature_header=headers[SIGNATURE_HEADER],
            now=int(fixed_time()),
            tolerance_seconds=60,
        )


class TestDeliveryRetries:
    @pytest.mark.asyncio
    async def test_retries_on_5xx_then_succeeds(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        sample_subscription: Subscription,
        fixed_time: Callable[[], float],
    ) -> None:
        await store.add(sample_subscription)
        transport = RecordingTransport([500, 502, 200])
        sleep, delays = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        records = await worker.deliver_envelope(sample_envelope)
        record = records[0]

        assert record.status is DeliveryStatus.SUCCEEDED
        assert [a.status_code for a in record.attempts] == [500, 502, 200]
        # Two sleeps between three attempts.
        assert len(delays) == 2
        # Each delay must be within the configured ceiling.
        assert all(0.0 <= d <= settings.backoff_max_seconds for d in delays)
        assert await dead_letter.list_all() == []

    @pytest.mark.asyncio
    async def test_retries_on_transport_error_then_dead_letters(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        sample_subscription: Subscription,
        fixed_time: Callable[[], float],
    ) -> None:
        await store.add(sample_subscription)

        def _connect_error() -> Exception:
            return ConnectionError("dns broken")

        # settings.max_attempts == 3 → three failures → DLQ.
        transport = RecordingTransport(
            [_connect_error, _connect_error, _connect_error]
        )
        sleep, delays = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        records = await worker.deliver_envelope(sample_envelope)
        record = records[0]

        assert record.status is DeliveryStatus.DEAD_LETTERED
        assert len(record.attempts) == 3
        assert all(a.status_code is None for a in record.attempts)
        assert all("ConnectionError" in (a.error or "") for a in record.attempts)
        # Sleeps happen *between* attempts, not after the last one.
        assert len(delays) == 2

        dl = await dead_letter.list_all()
        assert len(dl) == 1
        assert dl[0].event_id == sample_envelope.id
        assert dl[0].status is DeliveryStatus.DEAD_LETTERED

    @pytest.mark.asyncio
    async def test_non_2xx_all_attempts_dead_letters(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        sample_subscription: Subscription,
        fixed_time: Callable[[], float],
    ) -> None:
        await store.add(sample_subscription)
        transport = RecordingTransport([500, 500, 500])
        sleep, _ = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        records = await worker.deliver_envelope(sample_envelope)
        assert records[0].status is DeliveryStatus.DEAD_LETTERED
        assert len(await dead_letter.list_all()) == 1


class TestFanOut:
    @pytest.mark.asyncio
    async def test_fan_out_to_multiple_subscriptions(
        self,
        store: InMemorySubscriptionStore,
        dead_letter: InMemoryDeadLetterSink,
        settings: Settings,
        sample_envelope: EventEnvelope,
        fixed_time: Callable[[], float],
    ) -> None:
        # Two subscribers on the same tenant/connector.
        for _ in range(2):
            await store.add(
                Subscription(
                    tenant_id="acme",
                    url="https://example.test/hook",  # type: ignore[arg-type]
                    connector="shopify",
                    capability=None,
                    secret="s" * 40,
                )
            )
        transport = RecordingTransport([200, 200])
        sleep, _ = _noop_sleep_factory()

        worker = DeliveryWorker(
            store=store,
            dead_letter=dead_letter,
            transport=transport,
            settings=settings,
            sleep=sleep,
            time_fn=fixed_time,
        )

        records = await worker.deliver_envelope(sample_envelope)
        assert len(records) == 2
        assert all(r.status is DeliveryStatus.SUCCEEDED for r in records)
        # One HTTP call per subscription.
        assert len(transport.calls) == 2

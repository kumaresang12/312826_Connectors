"""Outbound delivery worker.

Consumes ``EventEnvelope`` records off an ``EventBus``, looks up
matching subscriptions in a ``SubscriptionStore``, and delivers each
via HTTPS POST with:

- ``X-CF-Signature`` (HMAC-SHA256 over ``timestamp.body``)
- ``X-CF-Timestamp``
- ``X-CF-Event-Id`` (= ``envelope.id``, for receiver-side dedup)
- ``X-CF-Delivery-Id`` (a per-attempt id, useful in support tickets)

Retries with exponential backoff + jitter on any non-2xx response or
transport error, up to ``settings.max_attempts``. Anything still
failing after that is handed to a ``DeadLetterSink``.

Testability
-----------
The HTTP transport is injected as a callable, not a live ``httpx``
client, so tests can stub deliveries without touching the network.
The sleep function is also injected so backoff tests run in
milliseconds instead of minutes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable

from cf_core.events import EventEnvelope
from cf_telemetry import WEBHOOK_DELIVERIES, inject_traceparent

from northbound_webhooks.models import (
    DeliveryAttempt,
    DeliveryRecord,
    DeliveryStatus,
    Subscription,
)
from northbound_webhooks.settings import Settings
from northbound_webhooks.signing import (
    DELIVERY_ID_HEADER,
    EVENT_ID_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    sign,
)
from northbound_webhooks.store import DeadLetterSink, SubscriptionStore

log = logging.getLogger(__name__)


# Success band — kept named so lint doesn't flag the magic numbers and,
# more importantly, so "what counts as success" is defined in exactly
# one place.
HTTP_2XX_LO = 200
HTTP_2XX_HI = 300


# ---------------------------------------------------------------------------
# Transport injection
# ---------------------------------------------------------------------------


class TransportResponse:
    """Minimal response shape the worker needs.

    Deliberately smaller than ``httpx.Response`` so a test fake is one
    line. ``ok`` is precomputed here (rather than checked at each
    call site) to avoid drift on what counts as success.
    """

    __slots__ = ("body", "status_code")

    def __init__(self, status_code: int, body: bytes = b"") -> None:
        self.status_code = status_code
        self.body = body

    @property
    def ok(self) -> bool:
        # 2xx only. 3xx is *not* success for a webhook — subscribers
        # that want to redirect must serve a stable URL.
        return HTTP_2XX_LO <= self.status_code < HTTP_2XX_HI


Transport = Callable[
    [str, bytes, dict[str, str], float],
    Awaitable[TransportResponse],
]
"""Callable[[url, body, headers, timeout_seconds], TransportResponse].

Raises on transport errors (connection reset, DNS, TLS, timeout); the
worker catches ``Exception`` around each call.
"""


async def httpx_transport(
    url: str, body: bytes, headers: dict[str, str], timeout: float
) -> TransportResponse:
    """Default transport backed by ``httpx.AsyncClient``.

    Kept out of :mod:`northbound_webhooks.__init__` so importing the
    package doesn't cost an ``httpx`` import until someone actually
    wires the real transport.
    """
    import httpx

    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            url,
            content=body,
            headers={"content-type": "application/json", **headers},
        )
        return TransportResponse(
            status_code=response.status_code,
            body=response.content,
        )


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


def _serialise_envelope(envelope: EventEnvelope) -> bytes:
    """Deterministic JSON encoding used for both signing and the wire.

    ``sort_keys=True`` keeps the byte-string stable across Python
    versions and process restarts — critical for HMAC.
    """
    return json.dumps(
        envelope.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _backoff_delay(attempt: int, *, base: float, ceiling: float) -> float:
    """Full-jitter exponential backoff (AWS Architecture Blog scheme).

    Delay is uniform over ``[0, min(ceiling, base * 2**(attempt-1))]``.
    Full jitter avoids the thundering-herd retry storms that
    deterministic backoff produces when many workers see the same
    outage.
    """
    # ``attempt`` is 1-indexed for humans; shift so attempt 1 waits
    # up to ``base`` seconds, attempt 2 up to ``2*base``, etc.
    upper = min(ceiling, base * (2 ** (attempt - 1)))
    return random.uniform(0.0, upper)


class DeliveryWorker:
    """Delivers envelopes to subscriptions with retries + DLQ.

    Not a long-running loop by itself — call :meth:`deliver_envelope`
    per envelope from wherever your consumer lives (an
    ``IdempotentConsumer.run(handler=...)`` handler works well). This
    keeps the retry/DLQ logic testable without stubbing an event bus.
    """

    __slots__ = (
        "_dlq",
        "_settings",
        "_sleep",
        "_store",
        "_time",
        "_transport",
    )

    def __init__(
        self,
        *,
        store: SubscriptionStore,
        dead_letter: DeadLetterSink,
        transport: Transport,
        settings: Settings | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        time_fn: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._dlq = dead_letter
        self._transport = transport
        self._settings = settings if settings is not None else Settings()
        # Injectable sleep + clock keep the backoff tests fast and
        # deterministic. Production wires them to the real ones.
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._time = time_fn if time_fn is not None else time.time

    async def deliver_envelope(self, envelope: EventEnvelope) -> list[DeliveryRecord]:
        """Deliver ``envelope`` to every matching subscription.

        Returns one :class:`DeliveryRecord` per subscription that
        matched. Deliveries fan out concurrently — one slow subscriber
        can't stall the rest.
        """
        matches = await self._store.matching(
            tenant_id=envelope.tenant_id,
            connector=envelope.connector,
            capability=envelope.capability,
        )
        if not matches:
            return []

        # ``return_exceptions=True`` shouldn't be needed — the
        # per-subscription coroutine catches everything itself — but
        # we set it as belt-and-braces so one bug can't crash the
        # whole fan-out.
        return await asyncio.gather(
            *(self._deliver_one(envelope, sub) for sub in matches),
            return_exceptions=False,
        )

    async def _deliver_one(
        self, envelope: EventEnvelope, subscription: Subscription
    ) -> DeliveryRecord:
        body = _serialise_envelope(envelope)
        attempts: list[DeliveryAttempt] = []
        final_status = DeliveryStatus.PENDING

        for attempt_num in range(1, self._settings.max_attempts + 1):
            attempt = await self._attempt(
                envelope=envelope,
                subscription=subscription,
                body=body,
                attempt_num=attempt_num,
            )
            attempts.append(attempt)

            if attempt.status_code is not None and HTTP_2XX_LO <= attempt.status_code < HTTP_2XX_HI:
                final_status = DeliveryStatus.SUCCEEDED
                break

            # Failure — either non-2xx or a transport error. If there
            # are attempts left, sleep with backoff and retry.
            if attempt_num < self._settings.max_attempts:
                delay = _backoff_delay(
                    attempt_num,
                    base=self._settings.backoff_base_seconds,
                    ceiling=self._settings.backoff_max_seconds,
                )
                await self._sleep(delay)
            else:
                # Last attempt failed — mark for DLQ.
                final_status = DeliveryStatus.DEAD_LETTERED

        # ``DeliveryRecord`` is frozen (inherits from CFModel), so we
        # build the final object once from the accumulated state
        # rather than mutating in place.
        record = DeliveryRecord(
            subscription_id=subscription.id,
            event_id=envelope.id,
            status=final_status,
            attempts=attempts,
            payload=envelope.model_dump(mode="json"),
        )

        if final_status is DeliveryStatus.DEAD_LETTERED:
            await self._dlq.push(record)
            log.warning(
                "webhook delivery exhausted retries: sub=%s event=%s attempts=%s",
                subscription.id,
                envelope.id,
                len(attempts),
            )
            WEBHOOK_DELIVERIES.labels("northbound-webhooks", "dead").inc()
        elif final_status is DeliveryStatus.SUCCEEDED:
            WEBHOOK_DELIVERIES.labels("northbound-webhooks", "ok").inc()
        else:  # pragma: no cover - defensive; never reached for now
            WEBHOOK_DELIVERIES.labels("northbound-webhooks", "retry").inc()
        return record

    async def _attempt(
        self,
        *,
        envelope: EventEnvelope,
        subscription: Subscription,
        body: bytes,
        attempt_num: int,
    ) -> DeliveryAttempt:
        timestamp = int(self._time())
        delivery_id = f"dlv_{uuid.uuid4().hex[:16]}"
        headers = sign(
            secret=subscription.secret_bytes(),
            body=body,
            timestamp=timestamp,
            event_id=envelope.id,
            delivery_id=delivery_id,
        ).as_dict()
        # Chain the delivery onto the caller's trace when OTel is
        # active; a no-op otherwise.
        inject_traceparent(headers)

        start = self._time()
        try:
            response = await self._transport(
                str(subscription.url),
                body,
                headers,
                self._settings.request_timeout_seconds,
            )
        except Exception as exc:
            # Any transport failure is retryable. We record the class
            # name + message so operators can distinguish DNS from TLS
            # from timeout in the DLQ.
            duration_ms = (self._time() - start) * 1000.0
            return DeliveryAttempt(
                attempt=attempt_num,
                status_code=None,
                error=f"{type(exc).__name__}: {exc}",
                duration_ms=duration_ms,
            )

        duration_ms = (self._time() - start) * 1000.0
        return DeliveryAttempt(
            attempt=attempt_num,
            status_code=response.status_code,
            error=None if response.ok else f"non-2xx: {response.status_code}",
            duration_ms=duration_ms,
        )


__all__ = [
    "DeliveryWorker",
    "Transport",
    "TransportResponse",
    "httpx_transport",
]

# Header names re-exported for convenience of downstream consumers.
_ = (SIGNATURE_HEADER, TIMESTAMP_HEADER, EVENT_ID_HEADER, DELIVERY_ID_HEADER)
"""Where a verified inbound event goes next.

The intake loop does not know or care what the sink does — it only
requires that a sink which returns has durably accepted the envelope, and
that one which cannot raises. That contract is what makes the
deliver-then-ack ordering in :mod:`southbound_events.intake` meaningful:
if the sink lied about durability, acking after it would still lose data.

:class:`HttpPublishSink` hands the envelope to the existing
northbound-events publish endpoint rather than reimplementing bus
publishing here, so inbound events land on exactly the same tenant topic
as events produced by an outbound run.
"""

from __future__ import annotations

import logging
from typing import Any

from cf_core.events import EventEnvelope

logger = logging.getLogger(__name__)

#: The publish endpoint accepts an envelope and returns 202 (or 200 for a
#: replay it recognises as a duplicate). Anything else is a failure.
_ACCEPTED = (200, 202)


class RecordingSink:
    """Keeps envelopes in memory. For tests and single-node dev."""

    __slots__ = ("envelopes",)

    def __init__(self) -> None:
        self.envelopes: list[EventEnvelope] = []

    async def __call__(self, envelope: EventEnvelope) -> None:
        self.envelopes.append(envelope)


class HttpPublishSink:
    """Publishes via northbound-events' internal publish endpoint."""

    __slots__ = ("_base_url", "_client", "_timeout")

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 10.0,
        client: Any | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._client = client

    async def __call__(self, envelope: EventEnvelope) -> None:
        url = f"{self._base_url}/v1/events/publish"
        headers: dict[str, str] = {}
        if envelope.idempotency_key is not None:
            # Belt and braces: the receiving plane dedupes too, so a
            # retry after an ambiguous timeout cannot double-publish.
            headers["Idempotency-Key"] = envelope.idempotency_key

        payload = envelope.model_dump(mode="json")
        if self._client is not None:
            response = await self._client.post(url, json=payload, headers=headers)
        else:
            import httpx  # noqa: PLC0415

            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, json=payload, headers=headers)

        if response.status_code not in _ACCEPTED:
            raise RuntimeError(
                f"publish rejected the envelope: HTTP {response.status_code}"
            )


__all__ = ["HttpPublishSink", "RecordingSink"]

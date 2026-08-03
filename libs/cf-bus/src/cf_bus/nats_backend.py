"""NATS JetStream ``Bus`` implementation.

Wire model:

- **Publish** goes through the JetStream context so retention and
  deduplication configured on the stream apply. ``Nats-Msg-Id`` is set
  from ``EventEnvelope.msg_id`` so JetStream drops duplicates inside
  the stream's dedup window (2 min in ``cf_bus.layout``).
- **Subscribe** uses a durable *pull* consumer when ``group`` is
  supplied (competing consumers share the group name); otherwise a
  transient push subscription is used.
- Subject wildcards (``*``, ``>``) are passed through to JetStream
  unchanged — they mean the same thing there.

``nats-py`` is optional (``[nats]`` extra). Imports are deferred to
construction so ``import cf_bus`` doesn't require it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from cf_bus.envelope import EventEnvelope
from cf_bus.errors import BusBackendMissing

if TYPE_CHECKING:  # pragma: no cover - typing only
    from nats.aio.client import Client as NATSClient
    from nats.js import JetStreamContext


def _require_nats() -> None:
    try:
        import nats  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised via test
        raise BusBackendMissing(
            "nats-py is not installed — install the `[nats]` extra "
            "(`uv pip install 'cf-bus[nats]'`) to use NatsJetStreamBus."
        ) from exc


class NatsJetStreamBus:
    """Bus backend backed by NATS JetStream."""

    def __init__(self, *, servers: str | list[str]) -> None:
        _require_nats()
        self._servers = servers if isinstance(servers, list) else [servers]
        self._nc: NATSClient | None = None
        self._js: JetStreamContext | None = None
        self._closed = False

    # ------------------------------------------------------------------
    # Bus protocol
    # ------------------------------------------------------------------

    async def publish(self, envelope: EventEnvelope) -> None:
        if self._closed:
            raise RuntimeError("NatsJetStreamBus is closed")
        js = await self._ensure_js()
        headers = dict(envelope.headers)
        if envelope.msg_id is not None:
            # JetStream honours this header for its dedup window.
            headers["Nats-Msg-Id"] = envelope.msg_id
        await js.publish(
            envelope.subject,
            envelope.payload,
            headers=headers or None,
        )

    def subscribe(
        self,
        subject: str,
        *,
        group: str | None = None,
    ) -> AsyncIterator[EventEnvelope]:
        return self._iterate(subject, group)

    async def close(self) -> None:
        self._closed = True
        if self._nc is not None:
            await self._nc.drain()
            self._nc = None
        self._js = None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _ensure_js(self) -> JetStreamContext:
        if self._js is not None:
            return self._js
        import nats

        nc = await nats.connect(servers=self._servers)
        self._nc = nc
        self._js = nc.jetstream()
        return self._js

    async def _iterate(
        self, subject: str, group: str | None
    ) -> AsyncIterator[EventEnvelope]:
        js = await self._ensure_js()
        if group is not None:
            sub = await js.pull_subscribe(subject, durable=group)
        else:
            sub = await js.subscribe(subject)
        try:
            while not self._closed:
                if group is not None:
                    msgs = await sub.fetch(1, timeout=None)  # type: ignore[attr-defined]
                    msg = msgs[0]
                else:
                    msg = await sub.next_msg(timeout=None)  # type: ignore[attr-defined]
                envelope = EventEnvelope(
                    subject=msg.subject,
                    payload=msg.data or b"",
                    msg_id=self._extract_msg_id(msg),
                    headers=self._filter_headers(msg.headers or {}),
                )
                yield envelope
                # Ack after the caller resumed (async for pulled the next
                # item), matching at-least-once semantics.
                await msg.ack()
        finally:
            try:
                await sub.unsubscribe()
            except Exception:  # pragma: no cover - defensive
                pass

    @staticmethod
    def _extract_msg_id(msg: Any) -> str | None:
        headers = msg.headers or {}
        return headers.get("Nats-Msg-Id")

    @staticmethod
    def _filter_headers(headers: dict[str, str]) -> dict[str, str]:
        return {k: v for k, v in headers.items() if k != "Nats-Msg-Id"}


__all__ = ["NatsJetStreamBus"]

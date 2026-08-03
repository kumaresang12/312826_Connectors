"""Trait mixins \u2014 declarative markers plus helpers for connector authors.

Phase 0 shipped these as empty marker classes; Phase 2 keeps them as
markers (so ``isinstance`` still works for conformance) and adds:

- Small dataclasses/models describing the shape of the trait
  (``Cursor``, ``ChangeEvent``, ``BatchConfig``, ``StreamHeartbeat``,
  ``Chunk``).
- Async helpers that connectors can compose into ``execute()``. They
  are all optional \u2014 a plugin that only inherits the marker keeps
  working unchanged.

Design constraints
------------------
- **No new runtime dependencies.** All helpers are pure asyncio +
  stdlib. Real-world connectors will wire ``httpx``/``asyncpg`` inside
  their fetch/apply callbacks.
- **Backwards compatible.** Every existing subclass that inherited an
  empty marker keeps its behaviour; the helpers are new, additive
  methods with defaults.
- **Trait \u2194 capability parity.** Each mixin corresponds one-to-one
  with ``cf_core.CapabilityTrait``; conformance tests verify the pair.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

# =============================================================================
# Pagination
# =============================================================================

CursorT = TypeVar("CursorT")


@dataclass(frozen=True, slots=True)
class Page(Generic[CursorT]):
    """One page returned by a paginated fetch.

    ``next_cursor is None`` signals the end of the stream; iteration
    stops after yielding this page's records.
    """

    records: tuple[dict[str, Any], ...]
    next_cursor: CursorT | None


class SupportsPagination:
    """Plugin advertises capabilities with the ``PAGINATION`` trait.

    Concrete implementations use :meth:`paginate` from ``execute()``,
    passing a callback that fetches one page for a given cursor. The
    helper walks the pages and yields records one at a time so
    downstream code can treat the stream uniformly.
    """

    @staticmethod
    async def paginate(
        fetch_page: Callable[[CursorT | None], Awaitable[Page[CursorT]]],
        *,
        start_cursor: CursorT | None = None,
        max_pages: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Walk pages until the connector returns ``next_cursor=None``.

        Bounded by ``max_pages`` when provided (defensive default for
        buggy targets that never terminate).
        """
        cursor: CursorT | None = start_cursor
        pages_fetched = 0
        while True:
            page = await fetch_page(cursor)
            for record in page.records:
                yield record
            pages_fetched += 1
            if page.next_cursor is None:
                return
            if max_pages is not None and pages_fetched >= max_pages:
                return
            cursor = page.next_cursor


# =============================================================================
# CDC (Change Data Capture)
# =============================================================================


ChangeOp = Literal["insert", "update", "delete"]


@dataclass(frozen=True, slots=True)
class ChangeEvent:
    """One row-level change captured from a source.

    - ``op`` is the operation.
    - ``primary_key`` uniquely identifies the row within its stream.
    - ``before`` is the row image before the change (``None`` for
      inserts).
    - ``after`` is the row image after the change (``None`` for
      deletes).
    - ``source_position`` is an opaque cursor (LSN, GTID, resume link,
      Kafka offset) the runtime uses for checkpointing.
    - ``occurred_at`` is when the source recorded the change; the
      runtime timestamps arrival separately.
    """

    stream: str
    op: ChangeOp
    primary_key: dict[str, Any]
    source_position: str
    occurred_at: datetime
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None

    def to_record(self) -> dict[str, Any]:
        """Serialise to the record dict that ``execute()`` yields."""
        return {
            "stream": self.stream,
            "op": self.op,
            "primary_key": dict(self.primary_key),
            "source_position": self.source_position,
            "occurred_at": self.occurred_at.isoformat(),
            "before": dict(self.before) if self.before is not None else None,
            "after": dict(self.after) if self.after is not None else None,
        }


class SupportsCDC:
    """Plugin advertises capabilities with the ``CDC`` trait."""

    @staticmethod
    def emit(event: ChangeEvent) -> dict[str, Any]:
        """Convenience wrapper around ``ChangeEvent.to_record``.

        Kept as a mixin method so subclasses can override serialisation
        (e.g. wrap in a Debezium-shaped envelope) without touching
        every ``yield`` site.
        """
        return event.to_record()


# =============================================================================
# Batching
# =============================================================================


@dataclass(frozen=True, slots=True)
class BatchConfig:
    """Bounds on a single batch.

    A batch flushes when the FIRST of these limits is reached:

    - ``max_size``: record count ceiling.
    - ``max_bytes``: approximate serialised size ceiling (best-effort;
      helpers use ``len(repr(record))`` as a cheap proxy unless the
      caller provides ``size_of``).
    - ``max_latency``: seconds since the batch's first record was
      appended.

    Setting any bound to ``None`` disables it, but at least one must be
    finite.
    """

    max_size: int | None = 500
    max_bytes: int | None = 1_000_000
    max_latency: float | None = 1.0

    def __post_init__(self) -> None:
        if self.max_size is None and self.max_bytes is None and self.max_latency is None:
            raise ValueError("BatchConfig needs at least one finite bound")
        if self.max_size is not None and self.max_size <= 0:
            raise ValueError("max_size must be positive")
        if self.max_bytes is not None and self.max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if self.max_latency is not None and self.max_latency <= 0:
            raise ValueError("max_latency must be positive")


class SupportsBatching:
    """Plugin advertises capabilities with the ``BATCHING`` trait."""

    @staticmethod
    async def batched(
        source: AsyncIterable[dict[str, Any]],
        config: BatchConfig,
        *,
        size_of: Callable[[dict[str, Any]], int] | None = None,
        now: Callable[[], float] | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """Group an async record stream into bounded batches.

        Flushes when any configured bound is reached, and once more at
        end-of-stream if the current batch is non-empty.

        ``size_of`` estimates a record's serialised size in bytes; the
        default uses ``len(repr(record))`` which is cheap and correct
        enough for capacity planning.

        ``now`` is a monotonic clock injection point for tests. Defaults
        to ``asyncio.get_running_loop().time`` resolved on first use so
        this helper stays importable outside a running loop.
        """
        estimate = size_of if size_of is not None else _default_size
        clock = now if now is not None else asyncio.get_running_loop().time

        batch: list[dict[str, Any]] = []
        batch_bytes = 0
        started_at: float | None = None

        async for record in source:
            if started_at is None:
                started_at = clock()
            batch.append(record)
            batch_bytes += estimate(record)

            over_size = config.max_size is not None and len(batch) >= config.max_size
            over_bytes = config.max_bytes is not None and batch_bytes >= config.max_bytes
            over_latency = (
                config.max_latency is not None
                and started_at is not None
                and (clock() - started_at) >= config.max_latency
            )
            if over_size or over_bytes or over_latency:
                yield batch
                batch = []
                batch_bytes = 0
                started_at = None

        if batch:
            yield batch


def _default_size(record: dict[str, Any]) -> int:
    return len(repr(record))


# =============================================================================
# Streaming
# =============================================================================


@dataclass(frozen=True, slots=True)
class StreamHeartbeat:
    """A synthetic event emitted on an otherwise-idle stream.

    Runtimes use heartbeats to (a) advance watermarks even when there
    are no records, and (b) detect stalled consumers. They are
    distinguishable from real records by the ``_cf_heartbeat`` marker
    key.
    """

    at: datetime
    watermark: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "_cf_heartbeat": True,
            "at": self.at.isoformat(),
            "watermark": self.watermark,
            "attributes": dict(self.attributes),
        }


class SupportsStreaming:
    """Plugin advertises capabilities with the ``STREAMING`` trait."""

    @staticmethod
    async def with_heartbeats(
        source: AsyncIterable[dict[str, Any]],
        *,
        interval_seconds: float,
        make_heartbeat: Callable[[], StreamHeartbeat],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> AsyncIterator[dict[str, Any]]:
        """Interleave heartbeats into an otherwise-idle async record stream.

        If ``interval_seconds`` elapses between records, one heartbeat
        is yielded (serialised via ``StreamHeartbeat.to_record``). The
        countdown resets after every yielded record OR heartbeat.
        """
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        aiter_ = source.__aiter__()
        while True:
            fetch = asyncio.ensure_future(aiter_.__anext__())
            try:
                record = await asyncio.wait_for(fetch, timeout=interval_seconds)
            except TimeoutError:
                fetch.cancel()
                # Drain the cancelled future; suppress whatever it raises
                # (the awaited __anext__ can surface CancelledError, a real
                # exception, or StopAsyncIteration once cleaned up).
                with contextlib.suppress(BaseException):
                    await fetch
                yield make_heartbeat().to_record()
                # Small yield to the event loop before waiting again.
                await sleep(0)
                continue
            except StopAsyncIteration:
                return
            yield record


# =============================================================================
# Chunking
# =============================================================================


@dataclass(frozen=True, slots=True)
class Chunk:
    """One chunk of a chunked payload.

    ``total_chunks`` is ``None`` when the source can't declare the
    total up-front (streaming uploads); consumers must then rely on
    end-of-stream instead of counting.
    """

    index: int
    offset: int
    payload: bytes
    total_chunks: int | None = None

    @property
    def size(self) -> int:
        return len(self.payload)


class SupportsChunking:
    """Plugin advertises capabilities with the ``CHUNKING`` trait."""

    @staticmethod
    async def chunk_bytes(
        source: AsyncIterable[bytes],
        *,
        chunk_size: int,
    ) -> AsyncIterator[Chunk]:
        """Rechunk an async byte stream into fixed-size ``Chunk`` records.

        ``chunk_size`` MUST be positive. The last chunk may be smaller
        than ``chunk_size``. ``total_chunks`` is left as ``None`` on
        every emitted chunk because the total is not known ahead of
        end-of-stream.
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        buffer = bytearray()
        offset = 0
        index = 0
        async for piece in source:
            buffer.extend(piece)
            while len(buffer) >= chunk_size:
                payload = bytes(buffer[:chunk_size])
                del buffer[:chunk_size]
                yield Chunk(index=index, offset=offset, payload=payload)
                offset += chunk_size
                index += 1
        if buffer:
            yield Chunk(index=index, offset=offset, payload=bytes(buffer))


__all__ = [
    "BatchConfig",
    "ChangeEvent",
    "ChangeOp",
    "Chunk",
    "Page",
    "StreamHeartbeat",
    "SupportsBatching",
    "SupportsCDC",
    "SupportsChunking",
    "SupportsPagination",
    "SupportsStreaming",
]
"""Tests for Phase 2 Slice 2.2 \u2014 SDK trait helpers.

Covers the five trait mixins' new helpers:

- ``SupportsPagination.paginate`` walks pages until ``next_cursor is None``
  and respects ``max_pages``.
- ``SupportsCDC`` serialises ``ChangeEvent`` correctly, including the
  ``before``/``after`` shape for each operation.
- ``BatchConfig`` validation + ``SupportsBatching.batched`` flushes on
  size, byte, and latency bounds and drains at end-of-stream.
- ``SupportsStreaming.with_heartbeats`` interleaves synthetic
  heartbeats when the source is idle longer than the interval.
- ``SupportsChunking.chunk_bytes`` re-chunks an async byte stream at
  the requested boundary and preserves the tail as a shorter final
  chunk.

Backwards compatibility is verified separately: an empty subclass of
each mixin remains instantiable with no methods required.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from cf_core import CapabilityTrait
from cf_sdk import (
    BatchConfig,
    ChangeEvent,
    Chunk,
    Page,
    StreamHeartbeat,
    SupportsBatching,
    SupportsCDC,
    SupportsChunking,
    SupportsPagination,
    SupportsStreaming,
)

# ---------------------------------------------------------------------------
# Backwards compatibility \u2014 markers still work as empty base classes.
# ---------------------------------------------------------------------------


def test_mixins_are_still_empty_marker_classes() -> None:
    class MyPlugin(
        SupportsPagination,
        SupportsCDC,
        SupportsBatching,
        SupportsStreaming,
        SupportsChunking,
    ):
        pass

    p = MyPlugin()
    # `isinstance` on the markers still identifies advertised traits.
    assert isinstance(p, SupportsPagination)
    assert isinstance(p, SupportsCDC)
    assert isinstance(p, SupportsBatching)
    assert isinstance(p, SupportsStreaming)
    assert isinstance(p, SupportsChunking)


def test_trait_names_align_with_capability_trait_enum() -> None:
    # Guardrail: the mixins and the enum must stay in lock-step; renaming
    # one requires renaming the other. The membership check below is what
    # conformance tests will lean on.
    trait_values = {t.value for t in CapabilityTrait}
    expected = {"pagination", "cdc", "batching", "streaming", "chunking"}
    assert trait_values == expected


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


async def test_paginate_walks_until_next_cursor_is_none() -> None:
    pages = [
        Page(records=({"id": 1}, {"id": 2}), next_cursor="c1"),
        Page(records=({"id": 3},), next_cursor="c2"),
        Page(records=({"id": 4},), next_cursor=None),
    ]
    seen_cursors: list[str | None] = []

    async def fetch(cursor: str | None) -> Page[str]:
        seen_cursors.append(cursor)
        return pages[len(seen_cursors) - 1]

    out = [r async for r in SupportsPagination.paginate(fetch)]
    assert out == [{"id": 1}, {"id": 2}, {"id": 3}, {"id": 4}]
    assert seen_cursors == [None, "c1", "c2"]


async def test_paginate_respects_max_pages_ceiling() -> None:
    # Infinite cursor \u2014 must be bounded by max_pages.
    async def fetch(_cursor: str | None) -> Page[str]:
        return Page(records=({"n": 1},), next_cursor="more")

    out = [r async for r in SupportsPagination.paginate(fetch, max_pages=3)]
    assert len(out) == 3


async def test_paginate_starts_from_supplied_cursor() -> None:
    calls: list[str | None] = []

    async def fetch(cursor: str | None) -> Page[str]:
        calls.append(cursor)
        return Page(records=({"c": cursor},), next_cursor=None)

    out = [r async for r in SupportsPagination.paginate(fetch, start_cursor="resume-42")]
    assert out == [{"c": "resume-42"}]
    assert calls == ["resume-42"]


# ---------------------------------------------------------------------------
# CDC
# ---------------------------------------------------------------------------


def test_change_event_serialisation_shapes() -> None:
    now = datetime.now(UTC)
    insert = ChangeEvent(
        stream="orders",
        op="insert",
        primary_key={"id": 1},
        source_position="lsn/0/1",
        occurred_at=now,
        after={"id": 1, "amount": 100},
    )
    rec = SupportsCDC.emit(insert)
    assert rec["op"] == "insert"
    assert rec["before"] is None
    assert rec["after"] == {"id": 1, "amount": 100}
    assert rec["source_position"] == "lsn/0/1"

    delete = ChangeEvent(
        stream="orders",
        op="delete",
        primary_key={"id": 2},
        source_position="lsn/0/2",
        occurred_at=now,
        before={"id": 2, "amount": 50},
    )
    d = SupportsCDC.emit(delete)
    assert d["before"] == {"id": 2, "amount": 50}
    assert d["after"] is None


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


def test_batch_config_validation() -> None:
    with pytest.raises(ValueError):
        BatchConfig(max_size=None, max_bytes=None, max_latency=None)
    with pytest.raises(ValueError):
        BatchConfig(max_size=0)
    with pytest.raises(ValueError):
        BatchConfig(max_bytes=-1)
    with pytest.raises(ValueError):
        BatchConfig(max_latency=0)


async def _emit(records: list[dict[str, object]]) -> AsyncIterator[dict[str, object]]:
    for r in records:
        yield r


async def test_batched_flushes_on_size_bound() -> None:
    cfg = BatchConfig(max_size=2, max_bytes=None, max_latency=None)
    batches = [
        b
        async for b in SupportsBatching.batched(
            _emit([{"n": i} for i in range(5)]),
            cfg,
            now=lambda: 0.0,
        )
    ]
    assert [len(b) for b in batches] == [2, 2, 1]  # tail drained at end-of-stream


async def test_batched_flushes_on_byte_bound() -> None:
    cfg = BatchConfig(max_size=None, max_bytes=50, max_latency=None)
    # size_of returns 30 => two records = 60 bytes, over 50 => flush.
    batches = [
        b
        async for b in SupportsBatching.batched(
            _emit([{"n": 1}, {"n": 2}, {"n": 3}]),
            cfg,
            size_of=lambda _r: 30,
            now=lambda: 0.0,
        )
    ]
    assert [len(b) for b in batches] == [2, 1]


async def test_batched_flushes_on_latency_bound() -> None:
    cfg = BatchConfig(max_size=None, max_bytes=None, max_latency=1.0)
    # Clock jumps 2s per call \u2014 latency bound exceeded on the second check.
    calls = {"n": 0}

    def clock() -> float:
        v = calls["n"] * 2.0
        calls["n"] += 1
        return v

    batches = [
        b
        async for b in SupportsBatching.batched(
            _emit([{"n": i} for i in range(3)]),
            cfg,
            now=clock,
        )
    ]
    # Each iteration: first record starts at t=0, next clock reads t=2 -> flush.
    # Result: three single-record batches.
    assert all(len(b) == 1 for b in batches)
    assert len(batches) == 3


async def test_batched_yields_nothing_for_empty_source() -> None:
    cfg = BatchConfig(max_size=10, max_bytes=None, max_latency=None)
    batches = [
        b async for b in SupportsBatching.batched(_emit([]), cfg, now=lambda: 0.0)
    ]
    assert batches == []


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


async def test_with_heartbeats_forwards_records_untouched() -> None:
    async def source() -> AsyncIterator[dict[str, object]]:
        yield {"n": 1}
        yield {"n": 2}

    out = [
        r
        async for r in SupportsStreaming.with_heartbeats(
            source(),
            interval_seconds=10.0,
            make_heartbeat=lambda: StreamHeartbeat(at=datetime.now(UTC)),
        )
    ]
    assert out == [{"n": 1}, {"n": 2}]


async def test_with_heartbeats_emits_heartbeat_when_source_idle() -> None:
    async def slow_source() -> AsyncIterator[dict[str, object]]:
        await asyncio.sleep(0.5)  # longer than the interval below
        yield {"n": 1}

    hb_at = datetime(2025, 1, 1, tzinfo=UTC)
    out: list[dict[str, object]] = []
    async for rec in SupportsStreaming.with_heartbeats(
        slow_source(),
        interval_seconds=0.05,
        make_heartbeat=lambda: StreamHeartbeat(at=hb_at, watermark="wm-1"),
    ):
        out.append(rec)
        if len(out) >= 2:  # at least one heartbeat + one record
            break

    heartbeats = [r for r in out if r.get("_cf_heartbeat")]
    records = [r for r in out if not r.get("_cf_heartbeat")]
    assert heartbeats, "expected at least one heartbeat before the slow record arrived"
    assert heartbeats[0]["watermark"] == "wm-1"
    assert records in ([{"n": 1}], [])


async def test_with_heartbeats_rejects_non_positive_interval() -> None:
    async def src() -> AsyncIterator[dict[str, object]]:
        if False:
            yield {}

    with pytest.raises(ValueError):
        async for _ in SupportsStreaming.with_heartbeats(
            src(),
            interval_seconds=0,
            make_heartbeat=lambda: StreamHeartbeat(at=datetime.now(UTC)),
        ):
            pass


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------


async def _bytes(pieces: list[bytes]) -> AsyncIterator[bytes]:
    for p in pieces:
        yield p


async def test_chunk_bytes_splits_on_boundary() -> None:
    chunks = [
        c
        async for c in SupportsChunking.chunk_bytes(
            _bytes([b"abcdef", b"ghij"]),
            chunk_size=4,
        )
    ]
    assert [c.payload for c in chunks] == [b"abcd", b"efgh", b"ij"]
    assert [c.offset for c in chunks] == [0, 4, 8]
    assert [c.index for c in chunks] == [0, 1, 2]
    assert chunks[-1].size == 2


async def test_chunk_bytes_handles_exact_multiples() -> None:
    chunks = [
        c
        async for c in SupportsChunking.chunk_bytes(
            _bytes([b"12345678"]),
            chunk_size=4,
        )
    ]
    assert [c.payload for c in chunks] == [b"1234", b"5678"]


async def test_chunk_bytes_rejects_non_positive_size() -> None:
    async def collect() -> list[Chunk]:
        return [c async for c in SupportsChunking.chunk_bytes(_bytes([b"x"]), chunk_size=0)]

    with pytest.raises(ValueError):
        await collect()
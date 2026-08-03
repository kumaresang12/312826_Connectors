"""Unit tests for the token-bucket rate limiter."""

from __future__ import annotations

import pytest
from scheduler.buckets import InMemoryBucketStore, TokenBucket

# ---------------------------------------------------------------------------
# Construction validation
# ---------------------------------------------------------------------------


def test_rejects_non_positive_capacity() -> None:
    with pytest.raises(ValueError):
        TokenBucket(capacity=0, refill_rate=1)


def test_rejects_non_positive_refill_rate() -> None:
    with pytest.raises(ValueError):
        TokenBucket(capacity=1, refill_rate=0)


def test_rejects_non_positive_consume_amount() -> None:
    b = TokenBucket(capacity=1, refill_rate=1, now=lambda: 0.0)

    async def _try() -> None:
        with pytest.raises(ValueError):
            await b.try_consume(0)

    import asyncio

    asyncio.run(_try())


# ---------------------------------------------------------------------------
# Refill / consume behaviour \u2014 deterministic under an injected clock
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


async def test_starts_full() -> None:
    clock = _Clock()
    b = TokenBucket(capacity=3, refill_rate=1, now=clock)
    assert await b.available() == 3.0


async def test_consume_reduces_tokens() -> None:
    clock = _Clock()
    b = TokenBucket(capacity=3, refill_rate=1, now=clock)
    assert await b.try_consume() is True
    assert await b.available() == 2.0


async def test_refill_after_time() -> None:
    clock = _Clock()
    b = TokenBucket(capacity=5, refill_rate=2, now=clock)
    assert await b.try_consume(3) is True
    assert await b.available() == 2.0
    clock.advance(1.0)  # +2 tokens
    assert await b.available() == 4.0
    clock.advance(10.0)  # cap at capacity
    assert await b.available() == 5.0


async def test_consume_fails_when_empty() -> None:
    clock = _Clock()
    b = TokenBucket(capacity=1, refill_rate=1, now=clock)
    assert await b.try_consume() is True
    # No time passed \u2014 the bucket is dry.
    assert await b.try_consume() is False


async def test_consume_recovers_after_refill() -> None:
    clock = _Clock()
    b = TokenBucket(capacity=1, refill_rate=2, now=clock)
    assert await b.try_consume() is True
    assert await b.try_consume() is False
    clock.advance(0.5)  # +1 token at 2/s
    assert await b.try_consume() is True


# ---------------------------------------------------------------------------
# InMemoryBucketStore
# ---------------------------------------------------------------------------


async def test_store_returns_same_bucket_per_key() -> None:
    clock = _Clock()
    store = InMemoryBucketStore(now=clock)
    b1 = await store.get_or_create("acme:echo", capacity=5, refill_rate=1)
    b2 = await store.get_or_create("acme:echo", capacity=5, refill_rate=1)
    assert b1 is b2


async def test_store_isolates_different_keys() -> None:
    clock = _Clock()
    store = InMemoryBucketStore(now=clock)
    b_a = await store.get_or_create("acme:echo", capacity=1, refill_rate=1)
    b_b = await store.get_or_create("acme:other", capacity=1, refill_rate=1)
    assert b_a is not b_b
    assert await b_a.try_consume() is True
    # Draining one bucket does not affect the other.
    assert await b_b.try_consume() is True
    assert await b_a.try_consume() is False


async def test_store_snapshot_reflects_created_buckets() -> None:
    store = InMemoryBucketStore()
    await store.get_or_create("a", capacity=1, refill_rate=1)
    await store.get_or_create("b", capacity=1, refill_rate=1)
    snap = store.snapshot()
    assert set(snap.keys()) == {"a", "b"}

"""Token bucket rate limiter.

Design
------
- **Leaky-bucket semantics.** ``capacity`` tokens accumulate at
  ``refill_rate`` per second, bounded by the ``capacity`` ceiling. A
  submission consumes one token; if none are available the caller must
  either wait or reject the submission.
- **Async-safe.** Every state mutation is guarded by an ``asyncio.Lock``
  so concurrent submissions from different tasks don't race the
  refill+consume pair.
- **Monotonic clock.** ``asyncio.get_running_loop().time()`` is a
  monotonic-ish clock \u2014 not affected by wall-clock adjustments. Tests
  inject a fake clock via the ``now`` argument.

Storage
-------
- Buckets are stored in a ``BucketStore``. The default in-memory store
  hands out one ``TokenBucket`` per key; a Redis-backed store (future
  slice, behind the ``[redis]`` extra) synchronises across worker
  replicas.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Protocol, runtime_checkable


class TokenBucket:
    """A single leaky-bucket rate limiter."""

    __slots__ = ("_capacity", "_lock", "_now", "_refill_rate", "_tokens", "_updated_at")

    def __init__(
        self,
        *,
        capacity: float,
        refill_rate: float,
        now: Callable[[], float] | None = None,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        if refill_rate <= 0:
            raise ValueError("refill_rate must be positive")

        self._capacity = float(capacity)
        self._refill_rate = float(refill_rate)
        self._now = now
        # Start full so a fresh (tenant, connector) pair isn't
        # rate-limited on its first submission.
        self._tokens = float(capacity)
        self._updated_at = self._clock()
        self._lock = asyncio.Lock()

    @property
    def capacity(self) -> float:
        return self._capacity

    @property
    def refill_rate(self) -> float:
        return self._refill_rate

    async def try_consume(self, tokens: float = 1.0) -> bool:
        """Attempt to consume ``tokens``; return True on success."""
        if tokens <= 0:
            raise ValueError("tokens must be positive")
        async with self._lock:
            self._refill_locked()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    async def available(self) -> float:
        """Return the current token count (for tests + metrics)."""
        async with self._lock:
            self._refill_locked()
            return self._tokens

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _refill_locked(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._updated_at)
        self._tokens = min(self._capacity, self._tokens + elapsed * self._refill_rate)
        self._updated_at = now

    def _clock(self) -> float:
        if self._now is not None:
            return self._now()
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:
            # No running loop \u2014 fall back to a fresh loop's time, which
            # is 0 at process start. Only reached in tests that construct
            # a bucket outside an event loop.
            return 0.0


# ---------------------------------------------------------------------------
# BucketStore \u2014 pluggable per-key registry
# ---------------------------------------------------------------------------


@runtime_checkable
class BucketStore(Protocol):
    """Resolves a ``TokenBucket`` for a rate-limit key."""

    async def get_or_create(
        self,
        key: str,
        *,
        capacity: float,
        refill_rate: float,
    ) -> TokenBucket:  # pragma: no cover - protocol
        ...


class InMemoryBucketStore:
    """Process-local ``BucketStore``.

    Suitable for single-node deployments and tests. Multi-node fleets
    should use the Redis-backed store (future slice) so the token
    counts are shared across worker replicas.

    ``now`` is threaded through to every bucket the store creates \u2014
    tests inject a fake clock at the store level rather than per bucket.
    """

    __slots__ = ("_buckets", "_lock", "_now")

    def __init__(self, *, now: Callable[[], float] | None = None) -> None:
        self._buckets: dict[str, TokenBucket] = {}
        self._lock = asyncio.Lock()
        self._now = now

    async def get_or_create(
        self,
        key: str,
        *,
        capacity: float,
        refill_rate: float,
    ) -> TokenBucket:
        async with self._lock:
            existing = self._buckets.get(key)
            if existing is not None:
                return existing
            bucket = TokenBucket(
                capacity=capacity,
                refill_rate=refill_rate,
                now=self._now,
            )
            self._buckets[key] = bucket
            return bucket

    # Test helper \u2014 not part of the Protocol.
    def snapshot(self) -> dict[str, TokenBucket]:
        return dict(self._buckets)


__all__ = ["BucketStore", "InMemoryBucketStore", "TokenBucket"]

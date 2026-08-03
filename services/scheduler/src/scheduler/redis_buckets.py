"""Redis-backed ``BucketStore``.

Behind the ``[redis]`` optional extra so the default install stays
network-free. Uses a single Lua script per submission so refill and
consume happen atomically on the Redis side and multiple scheduler
replicas can share the same buckets without racing.

The Lua script stores two values per key:

* ``tokens``     - current token count (float).
* ``updated_at`` - the Redis-side monotonic timestamp (ms since epoch)
  at which ``tokens`` was last refreshed.

The client passes the current time and bucket parameters on every call
so buckets don't need to be pre-materialised in Redis.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from scheduler.buckets import TokenBucket


# The script returns 1 if the request was granted, 0 otherwise, plus the
# post-op token count. We keep the shape flat so the client doesn't have
# to parse a nested table.
_LUA_TRY_CONSUME = """
local key           = KEYS[1]
local capacity      = tonumber(ARGV[1])
local refill_rate   = tonumber(ARGV[2])
local now_ms        = tonumber(ARGV[3])
local requested     = tonumber(ARGV[4])
local ttl_ms        = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'updated_at')
local tokens = tonumber(data[1])
local updated_at = tonumber(data[2])
if tokens == nil then
  tokens = capacity
  updated_at = now_ms
end

local elapsed_s = math.max(0.0, (now_ms - updated_at) / 1000.0)
tokens = math.min(capacity, tokens + elapsed_s * refill_rate)

local granted = 0
if tokens >= requested then
  tokens = tokens - requested
  granted = 1
end

redis.call('HMSET', key, 'tokens', tokens, 'updated_at', now_ms)
redis.call('PEXPIRE', key, ttl_ms)
return {granted, tostring(tokens)}
"""


class _RedisBucket:
    """Adapter that satisfies the ``TokenBucket`` shape but talks to Redis.

    ``scheduler.SchedulerService`` only ever calls ``try_consume`` and
    reads ``capacity`` / ``refill_rate``, so we implement exactly those.
    """

    __slots__ = ("_capacity", "_client", "_key", "_now_ms", "_refill_rate", "_ttl_ms")

    def __init__(
        self,
        *,
        client: object,  # redis.asyncio.Redis
        key: str,
        capacity: float,
        refill_rate: float,
        ttl_ms: int,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self._client = client
        self._key = key
        self._capacity = float(capacity)
        self._refill_rate = float(refill_rate)
        self._ttl_ms = int(ttl_ms)
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))

    @property
    def capacity(self) -> float:
        return self._capacity

    @property
    def refill_rate(self) -> float:
        return self._refill_rate

    async def try_consume(self, tokens: float = 1.0) -> bool:
        if tokens <= 0:
            raise ValueError("tokens must be positive")
        granted, _remaining = await self._eval(tokens)
        return granted == 1

    async def available(self) -> float:
        # Peek without consuming: refill by asking for 0 tokens. The Lua
        # script requires a positive ``requested``, so we ask for the
        # smallest float that leaves the grant branch untaken when the
        # bucket is empty. Simpler: do a HGET + client-side refill.
        raw = await self._client.hmget(self._key, "tokens", "updated_at")  # type: ignore[attr-defined]
        tokens = float(raw[0]) if raw[0] is not None else self._capacity
        updated_at = int(raw[1]) if raw[1] is not None else self._now_ms()
        elapsed_s = max(0.0, (self._now_ms() - updated_at) / 1000.0)
        return min(self._capacity, tokens + elapsed_s * self._refill_rate)

    # ------------------------------------------------------------------

    async def _eval(self, requested: float) -> tuple[int, str]:
        result = await self._client.eval(  # type: ignore[attr-defined]
            _LUA_TRY_CONSUME,
            1,
            self._key,
            self._capacity,
            self._refill_rate,
            self._now_ms(),
            requested,
            self._ttl_ms,
        )
        return int(result[0]), result[1].decode() if isinstance(result[1], bytes) else str(result[1])


class RedisBucketStore:
    """``BucketStore`` implementation backed by a Redis instance.

    Every submission is one round-trip: the Lua script above performs
    refill + consume atomically so replicas can't oversell tokens by
    racing. Keys expire after ``ttl_seconds`` of inactivity so idle
    tenants don't accumulate rows forever.
    """

    __slots__ = ("_client", "_now_ms", "_prefix", "_ttl_ms")

    def __init__(
        self,
        client: object,  # redis.asyncio.Redis
        *,
        prefix: str = "cf:bucket:",
        ttl_seconds: int = 3600,
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self._client = client
        self._prefix = prefix
        self._ttl_ms = int(ttl_seconds * 1000)
        self._now_ms = now_ms

    async def get_or_create(
        self,
        key: str,
        *,
        capacity: float,
        refill_rate: float,
    ) -> TokenBucket:  # type: ignore[override]
        # ``_RedisBucket`` structurally matches ``TokenBucket`` (both are
        # accepted where the scheduler expects a bucket).
        return _RedisBucket(  # type: ignore[return-value]
            client=self._client,
            key=self._prefix + key,
            capacity=capacity,
            refill_rate=refill_rate,
            ttl_ms=self._ttl_ms,
            now_ms=self._now_ms,
        )


__all__ = ["RedisBucketStore"]

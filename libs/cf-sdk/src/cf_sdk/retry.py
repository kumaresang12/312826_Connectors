"""Retry helper for connector authors.

Design notes
------------
The SDK ships with a tiny built-in retry driver so `cf-sdk` stays
installable without extra dependencies. Users who want the richer
`tenacity` policy DSL can install the ``runtime`` extra and use
`tenacity` directly — this helper deliberately mirrors the subset of
its behaviour we depend on (jittered exponential backoff, retry only
on selected exception types) so swapping between them is cheap.

The helper is:

- **async-only**: connectors are `async def`; syncing the two forms
  would double the surface area for no benefit.
- **retries on `RetryableError` by default**: matches the platform's
  error taxonomy (`cf_sdk.errors`). Callers can widen or narrow via
  the ``retry_on`` argument.
- **deterministic under a seeded RNG**: tests can inject a
  ``random.Random`` instance to get reproducible sleeps.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import TypeVar

from cf_sdk.errors import RateLimitedError, RetryableError

T = TypeVar("T")


class RetryPolicy:
    """Jittered exponential backoff, capped and bounded by attempts.

    Sleep for attempt ``n`` (1-indexed) is drawn from
    ``uniform(0, min(max_delay, base_delay * 2**(n-1)))``. This is the
    "full jitter" schedule from the AWS Architecture Blog; it minimises
    thundering-herd on shared targets without needing coordination.
    """

    __slots__ = ("_rng", "base_delay", "max_attempts", "max_delay")

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        base_delay: float = 0.1,
        max_delay: float = 30.0,
        rng: random.Random | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if base_delay <= 0:
            raise ValueError("base_delay must be > 0")
        if max_delay < base_delay:
            raise ValueError("max_delay must be >= base_delay")
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._rng = rng if rng is not None else random.Random()

    def compute_sleep(self, attempt: int, *, hint: float | None = None) -> float:
        """Sleep length before ``attempt`` (1-indexed).

        If the last exception provided a ``retry_after_seconds`` hint
        (via ``RateLimitedError``), that takes precedence — the target
        told us how long to wait and we listen.
        """
        if hint is not None and hint > 0:
            return min(hint, self.max_delay)
        # attempt is the NEXT attempt number, so backoff exponent is attempt-2
        # (no sleep before attempt 1; first backoff before attempt 2 = 2**0).
        exp = max(0, attempt - 2)
        ceiling = min(self.max_delay, self.base_delay * (2**exp))
        return self._rng.uniform(0.0, ceiling)


def retry_async(
    *,
    policy: RetryPolicy | None = None,
    retry_on: type[BaseException] | tuple[type[BaseException], ...] = RetryableError,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Decorate an async function with the SDK's default retry driver.

    Example::

        @retry_async()
        async def fetch(url: str) -> dict:
            ...

    Parameters
    ----------
    policy:
        The backoff schedule. Defaults to ``RetryPolicy()`` — 3 attempts,
        100 ms base, 30 s ceiling, full jitter.
    retry_on:
        Exception types that trigger a retry. Anything else propagates.
        Defaults to ``RetryableError`` (matches the SDK error taxonomy).
    sleep:
        Injection point for tests; defaults to ``asyncio.sleep``.
    """

    active_policy = policy if policy is not None else RetryPolicy()

    def decorate(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @wraps(fn)
        async def wrapper(*args: object, **kwargs: object) -> T:
            last_exc: BaseException | None = None
            for attempt in range(1, active_policy.max_attempts + 1):
                try:
                    return await fn(*args, **kwargs)
                except retry_on as exc:
                    last_exc = exc
                    if attempt == active_policy.max_attempts:
                        raise
                    hint = getattr(exc, "retry_after_seconds", None)
                    delay = active_policy.compute_sleep(attempt + 1, hint=hint)
                    if delay > 0:
                        await sleep(delay)
            # Unreachable — the loop either returns or re-raises — but
            # keep the assertion so a future refactor can't silently
            # fall through.
            assert last_exc is not None  # pragma: no cover
            raise last_exc  # pragma: no cover

        return wrapper

    return decorate


__all__ = [
    "RateLimitedError",
    "RetryPolicy",
    "retry_async",
]
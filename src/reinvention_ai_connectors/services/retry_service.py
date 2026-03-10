import logging
from typing import Awaitable, Callable, Optional, Tuple, TypeVar
from unittest.mock import MagicMock

import httpx

# Make tenacity optional for testing
try:
    from tenacity import (
        AsyncRetrying,
        retry_if_exception,
        stop_after_attempt,
        wait_exponential_jitter,
    )
    HAS_TENACITY = True
except ImportError:
    HAS_TENACITY = False
    AsyncRetrying = MagicMock
    retry_if_exception = MagicMock
    stop_after_attempt = MagicMock
    wait_exponential_jitter = MagicMock

from reinvention_ai_connectors.schemas.invoke import RetryPolicy

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryExhaustedError(Exception):
    """Raised when all retry attempts are exhausted. Message matches the warning for API response."""

    def __init__(self, operation_name: str, attempt: int, max_attempts: int, reason: str):
        self.operation_name = operation_name
        self.attempt = attempt
        self.max_attempts = max_attempts
        self.reason = reason
        message = f"[RetryService] {operation_name} failed. Failure reason: {reason}"
        super().__init__(message)

RETRYABLE_HTTP_STATUS_CODES = {429, 500, 502, 503, 504}


def is_retryable_exception(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.PoolTimeout,
        ),
    )


class RetryService:
    def __init__(self, default_max_attempts: int = 3, default_backoff_sec: float = 1.0):
        self.default_max_attempts = default_max_attempts
        self.default_backoff_sec = default_backoff_sec

    def _resolve_policy(self, retry_policy: Optional[RetryPolicy]) -> Tuple[int, float]:
        if retry_policy:
            return retry_policy.max_attempts, retry_policy.backoff_ms / 1000.0
        return self.default_max_attempts, self.default_backoff_sec

    async def execute_with_retry(
        self,
        coro: Callable[[], Awaitable[T]],
        retry_policy: Optional[RetryPolicy] = None,
        operation_name: str = "operation",
    ) -> Tuple[T, int]:
        """
        Executes an async callable with retries.

        Returns:
            (result, retry_count)
        """
        if not HAS_TENACITY:
            # Fallback: just execute once without retry
            logger.warning("tenacity not installed, executing without retry")
            result = await coro()
            return result, 0
            
        max_attempts, base_delay = self._resolve_policy(retry_policy)
        attempts = 0

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential_jitter(initial=base_delay),
            retry=retry_if_exception(is_retryable_exception),
            reraise=True,
        ):
            with attempt:
                attempts += 1
                try:
                    return await coro(), attempts - 1
                except Exception as exc:
                    logger.warning(
                        "[RetryService] %s failed (attempt %s/%s): %s",
                        operation_name,
                        attempts,
                        max_attempts,
                        str(exc),
                    )
                    if attempts >= max_attempts:
                        raise RetryExhaustedError(
                            operation_name, attempts, max_attempts, str(exc)
                        ) from exc
                    raise

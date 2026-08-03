"""Pure retry-decision core.

This module is deliberately IO-free: given the attempt that just failed,
the attempt cap, and a backoff policy, it returns a :class:`RetryDecision`
— *retry after N seconds* or *dead-letter*. Everything with side effects
(Kafka, the side-store, the clock) lives in the adapters and is injected,
so this logic is trivially unit-testable and reused unchanged by both the
in-memory and SQL-backed paths.

Backoff reuses ``cf_sdk.retry.RetryPolicy`` (full-jitter capped
exponential) so the cross-run retry cadence matches the in-process retry
cadence connector authors already get — one schedule, one mental model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from cf_sdk.retry import RetryPolicy

RetryAction = Literal["retry", "dead_letter"]


@dataclass(frozen=True, slots=True)
class RetryDecision:
    """What to do with a run that just failed with ``retryable_error``.

    ``next_attempt`` is the 1-indexed attempt number the re-enqueued run
    would carry (``attempt + 1``). For a ``dead_letter`` decision it is
    reported for observability but no re-enqueue happens.
    """

    action: RetryAction
    next_attempt: int
    delay_seconds: float
    reason: str


def decide_retry(
    *,
    attempt: int,
    max_attempts: int,
    policy: RetryPolicy,
    retry_after_hint: float | None = None,
) -> RetryDecision:
    """Decide whether a failed run should be retried or dead-lettered.

    Parameters
    ----------
    attempt:
        The 1-indexed attempt number that *just failed* (i.e. the
        ``attempts`` on the ``RunResult``). Attempt 1 is the first run.
    max_attempts:
        Total attempts allowed before dead-lettering. ``max_attempts=1``
        means "never retry" — the first failure dead-letters.
    policy:
        Backoff schedule; ``compute_sleep`` yields the delay before the
        next attempt.
    retry_after_hint:
        Optional server-provided ``Retry-After`` (seconds). When present
        and positive it takes precedence over the computed backoff, capped
        at the policy ceiling — the target told us how long to wait.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    next_attempt = attempt + 1
    if attempt >= max_attempts:
        return RetryDecision(
            action="dead_letter",
            next_attempt=next_attempt,
            delay_seconds=0.0,
            reason=f"max_attempts_exhausted ({attempt}/{max_attempts})",
        )

    delay = policy.compute_sleep(next_attempt, hint=retry_after_hint)
    return RetryDecision(
        action="retry",
        next_attempt=next_attempt,
        delay_seconds=delay,
        reason="retryable_error",
    )


__all__ = ["RetryAction", "RetryDecision", "decide_retry"]

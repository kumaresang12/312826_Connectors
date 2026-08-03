"""Unit tests for the pure retry-decision core."""

from __future__ import annotations

import random

import pytest
from cf_sdk.retry import RetryPolicy
from retry_orchestrator.core import decide_retry


def _policy(*, max_attempts: int = 5) -> RetryPolicy:
    # Seed the RNG so the jittered backoff is deterministic in assertions.
    return RetryPolicy(
        max_attempts=max_attempts,
        base_delay=1.0,
        max_delay=60.0,
        rng=random.Random(1234),
    )


class TestDecideRetry:
    def test_first_failure_is_retried(self) -> None:
        d = decide_retry(attempt=1, max_attempts=5, policy=_policy())
        assert d.action == "retry"
        assert d.next_attempt == 2
        assert d.delay_seconds >= 0.0

    def test_last_allowed_attempt_dead_letters(self) -> None:
        d = decide_retry(attempt=5, max_attempts=5, policy=_policy())
        assert d.action == "dead_letter"
        assert d.next_attempt == 6
        assert d.delay_seconds == 0.0
        assert "exhausted" in d.reason

    def test_max_attempts_one_never_retries(self) -> None:
        d = decide_retry(attempt=1, max_attempts=1, policy=_policy(max_attempts=1))
        assert d.action == "dead_letter"

    def test_backoff_grows_with_attempt(self) -> None:
        # Full jitter draws from [0, ceiling]; ceiling grows exponentially,
        # so a high-attempt draw can exceed a low-attempt draw. Assert the
        # ceiling relationship via the max over several samples instead.
        def sample_max(attempt: int) -> float:
            return max(
                decide_retry(
                    attempt=attempt,
                    max_attempts=20,
                    policy=RetryPolicy(
                        max_attempts=20,
                        base_delay=1.0,
                        max_delay=1_000.0,
                        rng=random.Random(seed),
                    ),
                ).delay_seconds
                for seed in range(200)
            )

        assert sample_max(1) < sample_max(5)

    def test_retry_after_hint_takes_precedence(self) -> None:
        d = decide_retry(
            attempt=1,
            max_attempts=5,
            policy=_policy(),
            retry_after_hint=12.0,
        )
        assert d.action == "retry"
        assert d.delay_seconds == 12.0

    def test_retry_after_hint_capped_at_max_delay(self) -> None:
        d = decide_retry(
            attempt=1,
            max_attempts=5,
            policy=_policy(),
            retry_after_hint=9_999.0,
        )
        assert d.delay_seconds == 60.0

    def test_invalid_attempt_rejected(self) -> None:
        with pytest.raises(ValueError, match="attempt must be"):
            decide_retry(attempt=0, max_attempts=5, policy=_policy())

    def test_invalid_max_attempts_rejected(self) -> None:
        with pytest.raises(ValueError, match="max_attempts must be"):
            decide_retry(attempt=1, max_attempts=0, policy=_policy())

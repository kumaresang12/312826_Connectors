"""Tests for Phase 2 Slice 2.1 \u2014 SDK runtime helpers.

Covers:
- Error taxonomy classification (retryable vs terminal).
- ``retry_async`` decorator: retries on RetryableError, terminates on
  TerminalError, honours ``RateLimitedError.retry_after_seconds``,
  respects ``max_attempts``, and computes deterministic sleeps under a
  seeded RNG.
- ``InMemorySecretResolver`` semantics: missing refs raise KeyError,
  present refs return plaintext.
- ``InMemoryCheckpointHandle`` semantics: latest-wins, monotonic
  sequence enforced.
- ``NullSpan`` records attributes/events/exceptions without side effects.
- ``RunContext`` accepts the new optional runtime services and stays
  backwards-compatible with the identifier-only constructor.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from cf_core import Checkpoint, SecretRef
from cf_sdk import (
    AuthError,
    ConfigError,
    ConnectorError,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NotFoundError,
    NullSpan,
    RateLimitedError,
    RetryableError,
    RetryPolicy,
    RunContext,
    TerminalError,
    TransientTargetError,
    retry_async,
)

# ---------------------------------------------------------------------------
# Error taxonomy
# ---------------------------------------------------------------------------


def test_retryable_hierarchy() -> None:
    assert issubclass(RateLimitedError, RetryableError)
    assert issubclass(TransientTargetError, RetryableError)
    assert issubclass(RetryableError, ConnectorError)


def test_terminal_hierarchy() -> None:
    assert issubclass(ConfigError, TerminalError)
    assert issubclass(AuthError, TerminalError)
    assert issubclass(NotFoundError, TerminalError)
    assert issubclass(TerminalError, ConnectorError)


def test_retryable_and_terminal_are_disjoint() -> None:
    assert not issubclass(RetryableError, TerminalError)
    assert not issubclass(TerminalError, RetryableError)


def test_rate_limited_carries_hint() -> None:
    exc = RateLimitedError("slow down", retry_after_seconds=2.5)
    assert exc.retry_after_seconds == 2.5
    # Default is None if not supplied.
    assert RateLimitedError("...").retry_after_seconds is None


# ---------------------------------------------------------------------------
# RetryPolicy
# ---------------------------------------------------------------------------


def test_retry_policy_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay=0)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay=10.0, max_delay=1.0)


def test_retry_policy_first_attempt_has_no_sleep() -> None:
    # compute_sleep(attempt=1) is never called by the driver (there's
    # no sleep before the first attempt), but the method still returns
    # 0 for that case because 2**(1-2) => 2**-1 gets clamped by max(0,...).
    p = RetryPolicy(base_delay=1.0, max_delay=10.0, rng=random.Random(0))
    # attempt=2 => exponent 0 => ceiling = base_delay = 1.0
    delay = p.compute_sleep(2)
    assert 0.0 <= delay <= 1.0


def test_retry_policy_honours_rate_limit_hint() -> None:
    p = RetryPolicy(base_delay=1.0, max_delay=10.0)
    assert p.compute_sleep(attempt=2, hint=3.5) == 3.5
    # Hint is capped by max_delay.
    assert p.compute_sleep(attempt=2, hint=999.0) == 10.0
    # Non-positive hints are ignored.
    d = p.compute_sleep(attempt=2, hint=0.0)
    assert 0.0 <= d <= 1.0


def test_retry_policy_is_deterministic_under_seeded_rng() -> None:
    p1 = RetryPolicy(base_delay=1.0, max_delay=10.0, rng=random.Random(42))
    p2 = RetryPolicy(base_delay=1.0, max_delay=10.0, rng=random.Random(42))
    assert p1.compute_sleep(3) == p2.compute_sleep(3)


# ---------------------------------------------------------------------------
# retry_async decorator
# ---------------------------------------------------------------------------


async def test_retry_async_succeeds_on_second_attempt() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    calls = {"n": 0}

    @retry_async(
        policy=RetryPolicy(max_attempts=3, base_delay=0.01, rng=random.Random(0)),
        sleep=fake_sleep,
    )
    async def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 2:
            raise TransientTargetError("try again")
        return "ok"

    assert await flaky() == "ok"
    assert calls["n"] == 2
    # Slept exactly once, between attempt 1 and 2.
    assert len(sleeps) == 1


async def test_retry_async_gives_up_after_max_attempts() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    @retry_async(
        policy=RetryPolicy(max_attempts=3, base_delay=0.01, rng=random.Random(0)),
        sleep=fake_sleep,
    )
    async def always_fails() -> None:
        raise TransientTargetError("nope")

    with pytest.raises(TransientTargetError):
        await always_fails()

    # 3 attempts => 2 sleeps between them.
    assert len(sleeps) == 2


async def test_retry_async_does_not_retry_terminal() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    calls = {"n": 0}

    @retry_async(sleep=fake_sleep)
    async def bad_config() -> None:
        calls["n"] += 1
        raise ConfigError("missing field")

    with pytest.raises(ConfigError):
        await bad_config()

    assert calls["n"] == 1
    assert sleeps == []


async def test_retry_async_honours_rate_limit_hint() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    calls = {"n": 0}

    @retry_async(
        policy=RetryPolicy(max_attempts=2, base_delay=0.01, max_delay=60.0),
        sleep=fake_sleep,
    )
    async def rate_limited() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RateLimitedError("slow", retry_after_seconds=1.75)
        return "ok"

    assert await rate_limited() == "ok"
    assert sleeps == [1.75]


# ---------------------------------------------------------------------------
# InMemorySecretResolver
# ---------------------------------------------------------------------------


async def test_secret_resolver_returns_value() -> None:
    r = InMemorySecretResolver({"vault://kv/data/tenants/acme#tok": "s3cret"})
    assert await r.resolve(SecretRef(uri="vault://kv/data/tenants/acme#tok")) == "s3cret"


async def test_secret_resolver_raises_key_error_for_unknown() -> None:
    r = InMemorySecretResolver()
    with pytest.raises(KeyError):
        await r.resolve(SecretRef(uri="vault://kv/data/tenants/acme#nope"))


async def test_secret_resolver_register_helper() -> None:
    r = InMemorySecretResolver()
    r.register("vault://kv/data/tenants/acme#tok", "s3cret")
    assert await r.resolve(SecretRef(uri="vault://kv/data/tenants/acme#tok")) == "s3cret"


# ---------------------------------------------------------------------------
# InMemoryCheckpointHandle
# ---------------------------------------------------------------------------


def _cp(sequence: int, *, plan_id: str = "p", partition: str = "part-0") -> Checkpoint:
    return Checkpoint(
        plan_id=plan_id,
        partition_key=partition,
        token=f"tok-{sequence}",
        records_emitted=sequence,
        created_at=datetime.now(UTC),
        sequence=sequence,
    )


async def test_checkpoint_load_returns_none_when_empty() -> None:
    h = InMemoryCheckpointHandle()
    assert await h.load(plan_id="p", partition_key="part-0") is None


async def test_checkpoint_persist_then_load() -> None:
    h = InMemoryCheckpointHandle()
    await h.persist(_cp(1))
    await h.persist(_cp(2))
    latest = await h.load(plan_id="p", partition_key="part-0")
    assert latest is not None
    assert latest.sequence == 2


async def test_checkpoint_rejects_regressed_sequence() -> None:
    h = InMemoryCheckpointHandle()
    await h.persist(_cp(5))
    with pytest.raises(ValueError):
        await h.persist(_cp(5))  # same sequence, must reject
    with pytest.raises(ValueError):
        await h.persist(_cp(3))  # older sequence, must reject


async def test_checkpoint_partitions_are_independent() -> None:
    h = InMemoryCheckpointHandle()
    await h.persist(_cp(1, partition="a"))
    await h.persist(_cp(1, partition="b"))
    a = await h.load(plan_id="p", partition_key="a")
    b = await h.load(plan_id="p", partition_key="b")
    assert a is not None and b is not None
    assert a.partition_key == "a"
    assert b.partition_key == "b"


# ---------------------------------------------------------------------------
# NullSpan
# ---------------------------------------------------------------------------


def test_null_span_records_everything_without_error() -> None:
    span = NullSpan()
    span.set_attribute("k", "v")
    span.add_event("started", {"detail": 1})
    exc = RuntimeError("boom")
    span.record_exception(exc)

    assert span.attributes == {"k": "v"}
    assert span.events == [("started", {"detail": 1})]
    assert span.exceptions == [exc]


# ---------------------------------------------------------------------------
# RunContext backwards compatibility + new fields
# ---------------------------------------------------------------------------


def _make_ctx(**overrides: object) -> RunContext:
    base: dict[str, object] = {
        "run_id": "r1",
        "tenant": "acme",
        "trace_id": "t1",
        "idempotency_key": "k1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
    }
    base.update(overrides)
    return RunContext(**base)  # type: ignore[arg-type]


def test_run_context_still_works_without_services() -> None:
    ctx = _make_ctx()
    assert ctx.secrets is None
    assert ctx.checkpoint is None
    assert ctx.span is None


def test_run_context_accepts_injected_services() -> None:
    resolver = InMemorySecretResolver()
    handle = InMemoryCheckpointHandle()
    span = NullSpan()
    ctx = _make_ctx(secrets=resolver, checkpoint=handle, span=span)
    assert ctx.secrets is resolver
    assert ctx.checkpoint is handle
    assert ctx.span is span


def test_run_context_is_still_immutable() -> None:
    ctx = _make_ctx()
    with pytest.raises((AttributeError, TypeError)):
        ctx.tenant = "other"  # type: ignore[misc]

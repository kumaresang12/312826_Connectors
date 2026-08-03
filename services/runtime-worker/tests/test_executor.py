"""Executor unit tests \u2014 run_once() outcomes and RunContext wiring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from _plugins import (
    BadValidatePlugin,
    EchoPlugin,
    RetryablePlugin,
    TerminalPlugin,
)
from cf_sdk import InMemoryCheckpointHandle, InMemorySecretResolver
from runtime_worker import Executor, RunRequest


def _req(**overrides: object) -> RunRequest:
    base: dict[str, object] = {
        "run_id": "run-1",
        "tenant": "acme",
        "connector": "echo",
        "connector_version": "0.1.0",
        "capability": "run",
        "config_values": {"a": 1, "b": 2},
        "secret_refs": {},
        "input": {},
        "idempotency_key": "idem-1",
        "trace_id": "trace-1",
        "deadline": datetime.now(UTC) + timedelta(seconds=30),
        "attempt": 1,
    }
    base.update(overrides)
    return RunRequest(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


async def test_run_once_success_yields_records_and_status_ok() -> None:
    ex = Executor()
    result = await ex.run_once(EchoPlugin(), _req())
    assert result.status == "ok"
    # EchoPlugin yields one record per config key + a final marker.
    assert len(result.records) == 3
    assert result.records[-1] == {"input": "done"}
    assert result.attempts == 1


async def test_run_once_populates_run_context_services() -> None:
    resolver = InMemorySecretResolver()
    handle = InMemoryCheckpointHandle()
    ex = Executor(secrets=resolver, checkpoints=handle)

    captured: dict[str, object] = {}

    class Capture(EchoPlugin):
        async def execute(self, context, config, plan):  # type: ignore[no-untyped-def, override]
            captured["secrets_is"] = context.secrets is resolver
            captured["checkpoint_is"] = context.checkpoint is handle
            captured["span_not_none"] = context.span is not None
            yield {"seen": True}

    result = await ex.run_once(Capture(), _req())
    assert result.status == "ok"
    assert captured == {
        "secrets_is": True,
        "checkpoint_is": True,
        "span_not_none": True,
    }


# ---------------------------------------------------------------------------
# Retryable path
# ---------------------------------------------------------------------------


async def test_run_once_marks_retryable_error() -> None:
    ex = Executor()
    result = await ex.run_once(RetryablePlugin(), _req(connector="retryable"))
    assert result.status == "retryable_error"
    assert result.error_type == "TransientTargetError"
    assert "temporarily unavailable" in (result.error_message or "")
    assert result.records == []


# ---------------------------------------------------------------------------
# Terminal path
# ---------------------------------------------------------------------------


async def test_run_once_marks_terminal_error_on_auth_failure() -> None:
    ex = Executor()
    result = await ex.run_once(TerminalPlugin(), _req(connector="terminal"))
    assert result.status == "terminal_error"
    assert result.error_type == "AuthError"


async def test_run_once_marks_terminal_error_when_validate_rejects() -> None:
    ex = Executor()
    result = await ex.run_once(BadValidatePlugin(), _req(connector="bad_validate"))
    assert result.status == "terminal_error"
    assert result.error_type == "ConfigError"


async def test_run_once_treats_unknown_exception_as_terminal() -> None:
    """Unknown exception types are conservatively DLQ'd, not retried."""

    class Boom(EchoPlugin):
        async def execute(self, context, config, plan):  # type: ignore[no-untyped-def, override]
            if False:  # pragma: no cover
                yield {}
            raise RuntimeError("unexpected")

    ex = Executor()
    result = await ex.run_once(Boom(), _req())
    assert result.status == "terminal_error"
    assert result.error_type == "RuntimeError"


# ---------------------------------------------------------------------------
# Naive-datetime deadline is normalised to UTC (no ValueError inside RunContext).
# ---------------------------------------------------------------------------


async def test_run_once_normalises_naive_deadline_to_utc() -> None:
    ex = Executor()
    result = await ex.run_once(
        EchoPlugin(),
        _req(deadline=datetime.now() + timedelta(seconds=30)),  # naive
    )
    assert result.status == "ok"


# ---------------------------------------------------------------------------
# Phase 9: PolicyGuard integration
# ---------------------------------------------------------------------------


async def test_run_once_denied_by_guard_produces_terminal_error() -> None:
    """When the guard is wired and denies, the run terminates cleanly.

    We wire a real `PolicyGuard` with a fake FGA that denies, and pass
    `guard_inputs` on the request. The executor should call the guard,
    catch the resulting `PolicyDenied` via its `TerminalError` branch,
    and return a `terminal_error` result — never invoking the plugin.
    """
    from dataclasses import dataclass

    from cf_sdk import PolicyGuard

    @dataclass(frozen=True)
    class _FGAResult:
        allowed: bool
        reason: str = ""

    class _DenyFGA:
        async def check(self, request: object) -> _FGAResult:
            return _FGAResult(False, "not enrolled")

    class _NeverEval:
        async def evaluate(self, **_: object) -> object:  # pragma: no cover
            raise AssertionError("policy fan-out must not run after fga deny")

    class _RecordingEcho(EchoPlugin):
        called: bool = False

        async def validate(self, config):  # type: ignore[no-untyped-def, override]
            _RecordingEcho.called = True
            await super().validate(config)

    guard = PolicyGuard(
        fga_client=_DenyFGA(),
        sod=_NeverEval(),
        blast_radius=_NeverEval(),
        wave=_NeverEval(),
    )
    ex = Executor(guard=guard)
    result = await ex.run_once(
        _RecordingEcho(),
        _req(
            guard_inputs={
                "tenant_id": "acme",
                "caller_id": "alice",
                "connector": "echo",
                "capability": "run",
                "classification": "ACTION",
            }
        ),
    )
    assert result.status == "terminal_error"
    assert result.error_type == "PolicyDenied"
    assert "not enrolled" in (result.error_message or "")
    assert _RecordingEcho.called is False


async def test_run_once_without_guard_inputs_skips_guard() -> None:
    """Backwards compat: a request without `guard_inputs` bypasses the guard.

    Even with a strict guard wired that would deny, the executor must
    ignore it when the request predates Phase 9.
    """
    from cf_sdk import PolicyGuard

    class _NeverFGA:
        async def check(self, request: object) -> object:  # pragma: no cover
            raise AssertionError("guard must not run without guard_inputs")

    class _NeverEval:
        async def evaluate(self, **_: object) -> object:  # pragma: no cover
            raise AssertionError

    guard = PolicyGuard(
        fga_client=_NeverFGA(),
        sod=_NeverEval(),
        blast_radius=_NeverEval(),
        wave=_NeverEval(),
    )
    ex = Executor(guard=guard)
    result = await ex.run_once(EchoPlugin(), _req())
    assert result.status == "ok"

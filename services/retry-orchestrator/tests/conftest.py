"""Shared fixtures + builders for retry-orchestrator tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from runtime_worker import RunRequest, RunResult


def make_request(
    *,
    connector: str = "github",
    tenant: str = "acme",
    capability: str = "list_issues",
    run_id: str = "run-1",
    attempt: int = 1,
) -> RunRequest:
    return RunRequest(
        run_id=run_id,
        tenant=tenant,
        connector=connector,
        connector_version="0.1.0",
        capability=capability,
        config_values={"base_url": "https://example.test"},
        secret_refs={"token": "vault://kv/data/github#token"},
        input={"since": "2026-01-01"},
        idempotency_key=f"idem-{run_id}",
        trace_id=f"trace-{run_id}",
        deadline=datetime.now(UTC) + timedelta(minutes=5),
        attempt=attempt,
    )


def make_result(
    request: RunRequest,
    *,
    status: str = "retryable_error",
    attempts: int | None = None,
) -> RunResult:
    return RunResult(
        run_id=request.run_id,
        tenant=request.tenant,
        connector=request.connector,
        capability=request.capability,
        status=status,
        records=[],
        error_type="RateLimitedError" if status == "retryable_error" else "TerminalError",
        error_message="target returned 429",
        attempts=attempts if attempts is not None else request.attempt,
    )

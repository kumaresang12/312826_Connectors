"""Tests for the orphaned-run reconciler (ingestion.run_reconciler).

The reconciler closes console runs stranded at ``running`` whose Temporal
workflow has since reached a *closed* state, and — crucially — leaves genuinely
running (or indeterminate) workflows untouched. These tests drive it with a
fake reporter + fake Temporal client so no live control-plane / Temporal server
is needed.
"""

from __future__ import annotations

import pytest
from ingestion.run_reconciler import reconcile_orphaned_runs
from ingestion.run_reporter import RunningRun
from temporalio.client import WorkflowExecutionStatus


class _Conn:
    """Minimal stand-in for bootstrap.ConnectionInfo (only .tenant / .id used)."""

    def __init__(self, tenant: str, conn_id: str) -> None:
        self.tenant = tenant
        self.id = conn_id


class _Desc:
    def __init__(self, status: WorkflowExecutionStatus) -> None:
        self.status = status


class _Handle:
    def __init__(self, status: WorkflowExecutionStatus | None) -> None:
        self._status = status

    async def describe(self) -> _Desc:
        if self._status is None:
            raise RuntimeError("workflow not found")
        return _Desc(self._status)


class _FakeClient:
    """Maps workflow_id → status; unknown ids raise (as a missing workflow)."""

    def __init__(self, statuses: dict[str, WorkflowExecutionStatus | None]) -> None:
        self._statuses = statuses
        self.described: list[str] = []

    def get_workflow_handle(self, workflow_id: str) -> _Handle:
        self.described.append(workflow_id)
        return _Handle(self._statuses.get(workflow_id))


class _FakeReporter:
    def __init__(self, running: dict[tuple[str, str], list[RunningRun]]) -> None:
        self._running = running
        self.closed: list[tuple[str, str, str | None]] = []
        self.listed: list[tuple[str, str]] = []

    async def list_running_runs(
        self, *, tenant: str, instance_id: str
    ) -> list[RunningRun]:
        self.listed.append((tenant, instance_id))
        return self._running.get((tenant, instance_id), [])

    async def close_run(
        self, run_id: str, *, status: str, error: str | None = None
    ) -> None:
        self.closed.append((run_id, status, error))


def _run(run_id: str, workflow_id: str) -> RunningRun:
    return RunningRun(run_id=run_id, workflow_id=workflow_id, capability="ingest:objects")


@pytest.mark.asyncio
async def test_closes_terminal_leaves_running() -> None:
    conn = _Conn("dev", "c1")
    reporter = _FakeReporter(
        {
            ("dev", "c1"): [
                _run("r-term", "wf-term"),
                _run("r-run", "wf-run"),
                _run("r-done", "wf-done"),
            ]
        }
    )
    client = _FakeClient(
        {
            "wf-term": WorkflowExecutionStatus.TERMINATED,
            "wf-run": WorkflowExecutionStatus.RUNNING,
            "wf-done": WorkflowExecutionStatus.COMPLETED,
        }
    )

    summary = await reconcile_orphaned_runs(client, reporter, connections=[conn])  # type: ignore[arg-type]

    assert summary.checked == 3
    assert summary.closed == 2
    closed = {run_id: (status, error) for run_id, status, error in reporter.closed}
    # Terminated → failed, with an explanatory reconcile message.
    assert closed["r-term"][0] == "failed"
    assert "TERMINATED" in (closed["r-term"][1] or "")
    # Completed → succeeded, no error attached.
    assert closed["r-done"] == ("succeeded", None)
    # Still-running workflow is never touched.
    assert "r-run" not in closed


@pytest.mark.asyncio
async def test_canceled_maps_to_cancelled_and_timed_out_to_failed() -> None:
    conn = _Conn("dev", "c1")
    reporter = _FakeReporter(
        {("dev", "c1"): [_run("r-cancel", "wf-cancel"), _run("r-timeout", "wf-timeout")]}
    )
    client = _FakeClient(
        {
            "wf-cancel": WorkflowExecutionStatus.CANCELED,
            "wf-timeout": WorkflowExecutionStatus.TIMED_OUT,
        }
    )

    summary = await reconcile_orphaned_runs(client, reporter, connections=[conn])  # type: ignore[arg-type]

    assert summary.closed == 2
    closed = {run_id: status for run_id, status, _ in reporter.closed}
    assert closed["r-cancel"] == "cancelled"
    assert closed["r-timeout"] == "failed"


@pytest.mark.asyncio
async def test_missing_workflow_is_left_alone() -> None:
    conn = _Conn("dev", "c1")
    reporter = _FakeReporter({("dev", "c1"): [_run("r-ghost", "wf-ghost")]})
    client = _FakeClient({"wf-ghost": None})  # describe() raises → treated as unknown

    summary = await reconcile_orphaned_runs(client, reporter, connections=[conn])  # type: ignore[arg-type]

    assert summary == type(summary)(checked=1, closed=0)
    assert reporter.closed == []


@pytest.mark.asyncio
async def test_deduplicates_connection_by_tenant_and_id() -> None:
    # Two corpora on one connection → the (tenant, id) is listed exactly once.
    conns = [_Conn("dev", "c1"), _Conn("dev", "c1")]
    reporter = _FakeReporter({("dev", "c1"): []})
    client = _FakeClient({})

    await reconcile_orphaned_runs(client, reporter, connections=conns)  # type: ignore[arg-type]

    assert reporter.listed == [("dev", "c1")]

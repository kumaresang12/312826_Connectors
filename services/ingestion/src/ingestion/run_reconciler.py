"""Converge orphaned console run rows with their Temporal workflow state.

The ingestion worker surfaces runs on the control-plane via
:class:`~ingestion.run_reporter.RunReporter`, which flips a run to
``succeeded`` / ``failed`` from *inside* the activity. A hard Temporal
``terminate`` (or a worker killed at exactly the wrong instant) skips that
path, so the console row is stranded at ``running`` forever even though nothing
is executing.

This module is the self-heal. Given the worker's Temporal client + reporter it
lists ``running`` ingest runs for the known connections, asks Temporal for each
workflow's real status, and closes any whose workflow has reached a *closed*
state.

Safety posture
--------------
- **Only ever closes rows Temporal confirms are closed.** A genuinely running
  workflow (``RUNNING`` / ``CONTINUED_AS_NEW``) is left untouched, and a row
  that is already terminal is never listed (it isn't ``running``).
- **Never closes on uncertainty.** A failed/absent ``describe`` leaves the row
  as-is for a later tick.
- **Idempotent + best-effort.** Once a row is closed it drops out of the
  ``running`` set; every error is logged and swallowed so reconciliation can
  never disturb a live ingest.

``temporalio`` is imported at module top-level, so (like ``temporal_worker``)
this module is only imported on the worker path — the lazy import in
``__main__`` keeps ``--check`` / ``--list`` free of the ``temporal`` extra.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from temporalio.client import Client, WorkflowExecutionStatus

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ingestion.bootstrap import ConnectionInfo
    from ingestion.run_reporter import RunReporter

log = logging.getLogger(__name__)

#: Temporal *closed* statuses → console terminal status. ``RUNNING`` and
#: ``CONTINUED_AS_NEW`` are intentionally absent: they are not closed, so a run
#: sitting on them is left alone.
_CLOSED_STATUS: dict[WorkflowExecutionStatus, str] = {
    WorkflowExecutionStatus.COMPLETED: "succeeded",
    WorkflowExecutionStatus.FAILED: "failed",
    WorkflowExecutionStatus.TIMED_OUT: "failed",
    WorkflowExecutionStatus.TERMINATED: "failed",
    WorkflowExecutionStatus.CANCELED: "cancelled",
}


@dataclass(frozen=True, slots=True)
class ReconcileSummary:
    """How many running runs were inspected and how many were converged."""

    checked: int = 0
    closed: int = 0


async def _closed_status(client: Client, workflow_id: str) -> tuple[str, str] | None:
    """Return ``(console_status, temporal_status_name)`` iff the workflow is closed.

    ``None`` means "leave the row alone": the workflow is still open, its status
    is one we don't map, or the describe call failed — we never close on
    uncertainty.
    """
    try:
        desc = await client.get_workflow_handle(workflow_id).describe()
    except Exception as exc:  # workflow gone / transport blip: don't touch the row
        log.debug("reconcile: describe %s failed (ignored): %s", workflow_id, exc)
        return None
    status = desc.status
    if status is None:  # Temporal types status as optional; treat as indeterminate
        return None
    mapped = _CLOSED_STATUS.get(status)
    if mapped is None:
        return None
    return mapped, status.name


async def reconcile_orphaned_runs(
    client: Client,
    reporter: RunReporter,
    *,
    connections: Iterable[ConnectionInfo],
) -> ReconcileSummary:
    """Close console runs stuck at ``running`` whose Temporal workflow has ended.

    Iterates each connection's ``running`` ingest runs, resolves the true
    workflow status from Temporal, and converges any closed ones. Returns a
    summary for logging. Deduplicates ``(tenant, connection)`` so multiple
    corpora on one connection are listed once.
    """
    checked = 0
    closed = 0
    seen: set[tuple[str, str]] = set()
    for conn in connections:
        key = (conn.tenant, conn.id)
        if key in seen:
            continue
        seen.add(key)
        running = await reporter.list_running_runs(
            tenant=conn.tenant, instance_id=conn.id
        )
        for run in running:
            checked += 1
            result = await _closed_status(client, run.workflow_id)
            if result is None:
                continue
            status, temporal_name = result
            error = (
                None
                if status == "succeeded"
                else (
                    f"Temporal workflow {temporal_name}; console run reconciled "
                    "to its terminal state (no in-activity finish was reported)."
                )
            )
            await reporter.close_run(run.run_id, status=status, error=error)
            closed += 1
            log.info(
                "reconcile: closed orphaned run %s (%s) -> %s [temporal=%s]",
                run.run_id,
                run.workflow_id,
                status,
                temporal_name,
            )
    return ReconcileSummary(checked=checked, closed=closed)


__all__ = ["ReconcileSummary", "reconcile_orphaned_runs"]

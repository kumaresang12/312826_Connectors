"""Temporal Schedules for periodic auto-ingestion (Workstream C).

Turns "connect once, stays fresh" into infrastructure: one **Temporal Schedule**
per ``(tenant, connector, corpus)`` fires the ingest workflow on an interval in
``auto`` mode, so the *first* run is a full backfill and every subsequent run is
a delta resuming from the last persisted cursor (the activity lowers ``auto`` by
reading the run store — see :func:`ingestion.durable.resolve_auto`).

Reconciliation, not migration
-----------------------------
:func:`reconcile_schedules` is **idempotent** and **create-if-absent**: it walks
the corpora the worker registered at boot and ensures a schedule exists for each
tenant, leaving already-present schedules untouched (so it never double-fires a
backfill). Running it every worker start is safe and is how a newly-created
connection gets picked up (the worker rebuilds its registry at boot). A brand
new schedule is created with ``trigger_immediately=True`` — that immediate fire
*is* the auto-backfill on (first) discovery.

Best-effort
-----------
Scheduling is an optimisation layered on the durable engine, not part of it: any
per-corpus failure is logged and skipped so one bad corpus never stops the
worker from serving the rest (or from accepting manual/other schedules' runs).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
    ScheduleUpdateInput,
)

from ingestion.durable import IngestRequest
from ingestion.temporal_worker import INGEST_TASK_QUEUE

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ingestion.bootstrap import CorpusRegistration

log = logging.getLogger(__name__)

#: Registered workflow name (the ``@workflow.defn`` name), referenced as a
#: string so this module doesn't import the workflow class.
_WORKFLOW_NAME = "CfIngestCorpusWorkflow"

#: Tenant sentinel used by the synthetic demo registration — never scheduled.
_PSEUDO_TENANT = "(any)"

#: Floor for the catch-up window. After downtime Temporal would otherwise try to
#: fire every missed interval; a small window (and OVERLAP_SKIP) collapses that
#: to a single catch-up run — which auto-delta makes cheap anyway.
_MIN_CATCHUP_SECONDS = 60


def schedule_id_for(*, tenant: str, connector: str, corpus: str) -> str:
    """Stable, human-readable schedule id (the reconcile idempotency key)."""
    return f"cf-ingest-{tenant}-{connector}-{corpus}"


@dataclass(frozen=True, slots=True)
class ScheduleReconcileResult:
    """Outcome of reconciling one corpus/tenant schedule."""

    schedule_id: str
    tenant: str
    connector: str
    corpus: str
    #: ``True`` if this call created (and immediately triggered) the schedule.
    created: bool
    #: ``True`` if the schedule already existed and its spec was updated in
    #: place (e.g. the configured interval changed).
    updated: bool = False
    error: str | None = None


def _desired_schedule(
    *,
    request: IngestRequest,
    interval: timedelta,
    catchup: timedelta,
    task_queue: str,
    overlap: ScheduleOverlapPolicy,
    tenant: str,
    connector: str,
    corpus: str,
    state: ScheduleState | None = None,
) -> Schedule:
    """Build the desired Schedule for a corpus (shared by create + update)."""
    return Schedule(
        action=ScheduleActionStartWorkflow(
            _WORKFLOW_NAME,
            args=[request],
            id=request.temporal_id(),
            task_queue=task_queue,
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=interval)]),
        policy=SchedulePolicy(overlap=overlap, catchup_window=catchup),
        state=state
        or ScheduleState(
            note=f"cf auto-ingest {connector}/{corpus} (tenant={tenant})"
        ),
    )


def _interval_of(schedule: Any) -> timedelta | None:
    """Extract the first interval from a Schedule spec, if any."""
    try:
        intervals = schedule.spec.intervals
    except AttributeError:
        return None
    return intervals[0].every if intervals else None


async def reconcile_schedules(
    client: Any,
    registrations: Sequence[CorpusRegistration],
    *,
    interval: timedelta,
    task_queue: str = INGEST_TASK_QUEUE,
    exclude_connectors: frozenset[str] = frozenset(),
    overlap: ScheduleOverlapPolicy = ScheduleOverlapPolicy.SKIP,
    update_existing: bool = True,
) -> list[ScheduleReconcileResult]:
    """Ensure a Temporal Schedule exists for every registered corpus/tenant.

    Create-if-absent: a new schedule fires immediately (the auto-backfill) then
    on ``interval``. When ``update_existing`` is set, an already-present
    schedule whose interval no longer matches is **updated in place** (its
    paused/state is preserved) — so changing ``CF_INGEST_SCHEDULE_INTERVAL_S``
    and restarting actually re-paces the schedule instead of silently keeping
    the old cadence.
    """
    catchup = timedelta(
        seconds=max(int(interval.total_seconds()) * 2, _MIN_CATCHUP_SECONDS)
    )
    results: list[ScheduleReconcileResult] = []
    for reg in registrations:
        if reg.connector in exclude_connectors:
            continue
        for tenant in reg.tenants:
            if tenant == _PSEUDO_TENANT:
                continue
            results.append(
                await _reconcile_one(
                    client,
                    reg=reg,
                    tenant=tenant,
                    interval=interval,
                    catchup=catchup,
                    task_queue=task_queue,
                    overlap=overlap,
                    update_existing=update_existing,
                )
            )
    return results


async def _reconcile_one(
    client: Any,
    *,
    reg: CorpusRegistration,
    tenant: str,
    interval: timedelta,
    catchup: timedelta,
    task_queue: str,
    overlap: ScheduleOverlapPolicy,
    update_existing: bool,
) -> ScheduleReconcileResult:
    sid = schedule_id_for(tenant=tenant, connector=reg.connector, corpus=reg.corpus)
    request = IngestRequest(
        tenant=tenant,
        connector=reg.connector,
        connector_version=reg.connector_version,
        corpus=reg.corpus,
        mode="auto",
    )
    result = ScheduleReconcileResult(
        schedule_id=sid, tenant=tenant, connector=reg.connector, corpus=reg.corpus,
        created=False,
    )
    schedule = _desired_schedule(
        request=request,
        interval=interval,
        catchup=catchup,
        task_queue=task_queue,
        overlap=overlap,
        tenant=tenant,
        connector=reg.connector,
        corpus=reg.corpus,
    )
    try:
        await client.create_schedule(sid, schedule, trigger_immediately=True)
    except ScheduleAlreadyRunningError:
        if not update_existing:
            log.info("schedule %s already exists; leaving as-is", sid)
            return result
        return await _maybe_update(
            client,
            sid=sid,
            interval=interval,
            catchup=catchup,
            task_queue=task_queue,
            overlap=overlap,
            request=request,
            reg=reg,
            tenant=tenant,
            base=result,
        )
    except Exception as exc:  # best-effort: one bad corpus must not stop others
        log.warning("failed to reconcile schedule %s (ignored): %s", sid, exc)
        return ScheduleReconcileResult(
            schedule_id=sid, tenant=tenant, connector=reg.connector,
            corpus=reg.corpus, created=False, error=f"{type(exc).__name__}: {exc}",
        )
    log.info(
        "created schedule %s (every %ss) + immediate backfill",
        sid,
        int(interval.total_seconds()),
    )
    return ScheduleReconcileResult(
        schedule_id=sid, tenant=tenant, connector=reg.connector,
        corpus=reg.corpus, created=True,
    )


async def _maybe_update(
    client: Any,
    *,
    sid: str,
    interval: timedelta,
    catchup: timedelta,
    task_queue: str,
    overlap: ScheduleOverlapPolicy,
    request: IngestRequest,
    reg: CorpusRegistration,
    tenant: str,
    base: ScheduleReconcileResult,
) -> ScheduleReconcileResult:
    """Update an existing schedule's spec iff its interval drifted from desired."""
    updated_flag = {"changed": False}

    def _updater(inp: ScheduleUpdateInput) -> ScheduleUpdate | None:
        current = inp.description.schedule
        if _interval_of(current) == interval:
            return None  # already at the desired cadence — leave untouched.
        updated_flag["changed"] = True
        # Preserve the live state (e.g. a manual pause) while re-pacing.
        new_schedule = _desired_schedule(
            request=request,
            interval=interval,
            catchup=catchup,
            task_queue=task_queue,
            overlap=overlap,
            tenant=tenant,
            connector=reg.connector,
            corpus=reg.corpus,
            state=current.state,
        )
        return ScheduleUpdate(schedule=new_schedule)

    try:
        await client.get_schedule_handle(sid).update(_updater)
    except Exception as exc:  # best-effort — never stop the worker
        log.warning("failed to update schedule %s (ignored): %s", sid, exc)
        return ScheduleReconcileResult(
            schedule_id=sid, tenant=tenant, connector=reg.connector,
            corpus=reg.corpus, created=False, error=f"{type(exc).__name__}: {exc}",
        )
    if updated_flag["changed"]:
        log.info("updated schedule %s to every %ss", sid, int(interval.total_seconds()))
    return ScheduleReconcileResult(
        schedule_id=sid, tenant=tenant, connector=reg.connector,
        corpus=reg.corpus, created=False, updated=updated_flag["changed"],
    )


__all__ = [
    "ScheduleReconcileResult",
    "reconcile_schedules",
    "schedule_id_for",
]

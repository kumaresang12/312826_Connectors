"""Recovering pipeline runs that stalled mid-flight.

``docs/connectors/pipelines.md`` §4.6. P2 gave a pipeline run one hook —
"the source run completed, fan out to the sinks" — and that hook is called from
two places, the Kafka results consumer and ``PATCH /v1/runs/{id}``. Neither
guarantees it *finishes*, and until this module existed nothing noticed:

* :func:`~control_plane_api.pipeline_sinks.apply_fan_out` catches every
  exception, by design, because it must never kill the consume loop or fail the
  caller's request. So a transient database error during the final write leaves
  the run at ``running`` with its sinks ``pending`` and only a log line to say
  so. No crash required.
* ``RunResultsConsumer`` runs with ``enable_auto_commit=True``, so offsets
  advance on a timer rather than after the handler. Lose the process between
  recording the source run terminal and writing the sink outcomes and the
  completion message is already acknowledged — nothing replays it.
* The pipeline run row is created *before* the source run and before dispatch,
  in separate transactions, so an interruption in between leaves a run with no
  source that will ever complete. Same outcome when dispatch never reaches the
  runtime plane at all.

The recovery is a periodic sweep over durable state, exactly like P3's schedule
trigger and P4's approval reconciler: a stalled run is a *row*, so the fix is a
query, not a resurrected coroutine. Two things make the sweep safe to run on
every replica:

**Claiming.** Work is taken with
:meth:`Repository.claim_pipeline_runs_for_reconcile`, which advances
``next_reconcile_at`` under a compare-and-set. Of two replicas ticking at the
same instant exactly one wins a given run.

**A bounded budget.** ``reconcile_attempts`` counts *recovery* attempts, and a
run that exhausts it is failed with ``error_type="reconcile_exhausted"`` rather
than retried forever. An inspection that finds a run healthy — its source is
still legitimately executing — costs nothing from that budget, so a slow
pipeline is never mistaken for a broken one.

Why not just make the Kafka lane replay
---------------------------------------
Committing offsets after the handler would close the *lost trigger* window, and
is worth doing, but it cannot be the whole answer: it does nothing for the
swallowed-exception case (the message was handled, badly) nor for a run whose
source was never dispatched, and it makes replay more frequent, which is only
safe because fan-out is now resumable. This sweep covers all three windows with
one mechanism.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from control_plane_api.pipeline_sinks import (
    STATUS_FAILED,
    SinkOutcome,
    apply_fan_out,
)

logger = logging.getLogger(__name__)

#: Terminal source-run states. A pipeline run whose source has reached one of
#: these should already have fanned out; if it has not, the hook was lost.
TERMINAL_RUN_STATUSES = frozenset({"succeeded", "failed", "cancelled"})

#: ``error_type`` on a run the reconciler stopped trying to recover. A distinct
#: value so "we gave up" is greppable and never confused with a sink failure.
ERROR_EXHAUSTED = "reconcile_exhausted"
#: ``error_type`` when the source run is missing or was never dispatched.
ERROR_NO_SOURCE = "source_run_never_completed"
#: ``error_type`` when the pipeline itself was deleted while a run was in
#: flight. Distinct from exhaustion because it is decidable on the first look:
#: there is no sink list to deliver to, so retrying can only waste the budget
#: and then report the wrong reason.
ERROR_PIPELINE_GONE = "pipeline_deleted"


@dataclass(frozen=True, slots=True)
class _GiveUp:
    """Verdict: this run cannot be recovered, so record why and close it."""

    error_type: str
    reason: str


@dataclass(frozen=True, slots=True)
class _Redrive:
    """Verdict: re-run the fan-out."""


REDRIVE = _Redrive()


class PipelineStallReconciler:
    """Re-drives pipeline runs stuck at ``running``.

    Shaped like :class:`~control_plane_api.pipeline_approvals.PipelineApprovalReconciler`
    on purpose — same loop, same claim, same "one bad row must not stall the
    others" isolation — because an operator should not have to learn two
    recovery mechanisms.
    """

    def __init__(
        self,
        *,
        repository: Any,
        sink_resolver: Any,
        tick_seconds: float = 30.0,
        # How long a run may sit at `running` before it is even a candidate.
        # Generous because the common case for a young `running` run is the
        # entirely healthy one: dispatched, and waiting on the runtime plane.
        grace_seconds: float = 120.0,
        # How long to wait for a source run to reach *any* terminal state
        # before concluding it was never dispatched. Must exceed the slowest
        # legitimate capability run, so it is deliberately hours, not minutes:
        # failing a healthy run is worse than recovering a dead one late.
        dispatch_deadline_seconds: float = 6 * 3600.0,
        max_attempts: int = 5,
        backoff_cap_seconds: float = 900.0,
        batch: int = 25,
    ) -> None:
        self._repo = repository
        self._resolver = sink_resolver
        self._tick = tick_seconds
        self._grace = grace_seconds
        self._dispatch_deadline = dispatch_deadline_seconds
        self._max_attempts = max_attempts
        self._backoff_cap = backoff_cap_seconds
        self._batch = batch
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if self._task is None:
            self._stopping.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - a bad tick must not kill it
                logger.exception("pipeline stall reconciler tick failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._tick)
            except TimeoutError:
                continue

    async def tick(self) -> int:
        """Sweep once. Returns how many runs were acted on."""

        now = datetime.now(UTC)
        stalled = await self._repo.claim_pipeline_runs_for_reconcile(
            status="running",
            now=now,
            # The lease only has to outlast one pass over the batch; the real
            # spacing between *retries* comes from the backoff below.
            lease_seconds=self._tick,
            stale_before=now - timedelta(seconds=self._grace),
            limit=self._batch,
        )
        acted = 0
        for prun in stalled:
            try:
                if await self._recover(prun, now=now):
                    acted += 1
            except Exception:  # one bad run must not stall the others
                logger.exception("failed to recover stalled pipeline run %s", prun.id)
        return acted

    async def _recover(self, prun: Any, *, now: datetime) -> bool:
        """Act on one stalled run. Returns whether anything was done."""

        source = await self._source_run(prun)
        verdict = await self._diagnose(prun, source, now=now)
        if verdict is None:
            return False
        if isinstance(verdict, _GiveUp):
            await self._fail(prun, error_type=verdict.error_type, reason=verdict.reason)
            return True
        await self._redrive(prun, source, now=now)
        return True

    async def _diagnose(
        self, prun: Any, source: Any, *, now: datetime
    ) -> _GiveUp | _Redrive | None:
        """What this run needs: nothing, a re-drive, or writing off.

        Separated from acting on it so each judgement is one readable line, and
        so a test can assert the *decision* without the side effects.
        """

        unusable = self._unusable_source(source)
        if unusable is not None:
            # A source that cannot report is only a problem once waiting has
            # stopped being plausible — before that, this is a healthy run.
            if prun.started_at > now - timedelta(seconds=self._dispatch_deadline):
                return None
            return _GiveUp(ERROR_NO_SOURCE, unusable)
        if await self._repo.get_pipeline(prun.pipeline_id) is None:
            # Nothing to deliver *to*. Decided before spending an attempt so the
            # run reports why it really died rather than "gave up after 5 tries".
            return _GiveUp(
                ERROR_PIPELINE_GONE,
                f"pipeline {prun.pipeline_id} was deleted while this run was in "
                "flight; its sinks can no longer be resolved",
            )
        if prun.reconcile_attempts >= self._max_attempts:
            return _GiveUp(
                ERROR_EXHAUSTED,
                f"sink fan-out did not complete after {prun.reconcile_attempts} recovery attempts",
            )
        # The source is terminal, so the fan-out either never ran or did not
        # finish. Either way it is worth re-driving: `apply_fan_out` adopts the
        # sinks that already delivered and only attempts the rest.
        return REDRIVE

    def _unusable_source(self, source: Any) -> str | None:
        """Why this run's source can never report, or ``None`` if it still can."""

        if source is None:
            # The pipeline run row was written and its source never was, or the
            # row it points at is gone.
            return "no source run was ever recorded for this pipeline run; it cannot complete"
        if source.status not in TERMINAL_RUN_STATUSES:
            return (
                f"source run {source.id} still {source.status} after "
                f"{self._dispatch_deadline / 3600:.0f}h; treating as never dispatched"
            )
        return None

    async def _redrive(self, prun: Any, source: Any, *, now: datetime) -> None:
        """Re-run the fan-out for a run whose source already finished."""

        attempt = prun.reconcile_attempts + 1
        logger.warning(
            "pipeline run %s stalled at running with source %s %s; "
            "re-driving fan-out (attempt %d/%d)",
            prun.id,
            source.id,
            source.status,
            attempt,
            self._max_attempts,
        )
        # Persisted *before* the attempt, and with the backoff already applied,
        # so an attempt that dies mid-flight still counts and still waits. The
        # other order would let a crash-looping run retry without limit.
        await self._repo.update_pipeline_run(
            prun.model_copy(
                update={
                    "reconcile_attempts": attempt,
                    "next_reconcile_at": now + self._backoff(attempt),
                }
            )
        )
        # Re-reads the run itself, so it sees the counter just written. The
        # pipeline run is named explicitly rather than followed from the source
        # run's back-link, because a run whose back-link was never written is
        # still perfectly recoverable — and is exactly the kind of run that ends
        # up here.
        await apply_fan_out(self._repo, self._resolver, source, pipeline_run_id=prun.id)

    def _backoff(self, attempt: int) -> timedelta:
        """Exponential, capped. Attempt 1 waits one tick, then doubles."""

        seconds = min(self._tick * (2 ** (attempt - 1)), self._backoff_cap)
        return timedelta(seconds=seconds)

    async def _source_run(self, prun: Any) -> Any:
        """The run that produced this pipeline run's records, if it exists."""

        if not prun.run_ids:
            return None
        return await self._repo.get_run(prun.run_ids[0])

    async def _fail(self, prun: Any, *, error_type: str, reason: str) -> None:
        """Give up on a run, leaving why on the record.

        Deliveries still ``pending`` become ``failed``: they were never
        attempted and now never will be, and leaving them ``pending`` under a
        ``failed`` run would misreport work as merely outstanding. Sinks that
        *did* deliver keep their outcome — the point of checkpointing is that a
        partial success stays legible after the run is written off.
        """

        rows = [
            {**row, "status": STATUS_FAILED, "error": reason}
            if str(row.get("status") or "") in ("", "pending")
            else row
            for row in (prun.sink_delivery or [])
        ]
        logger.error("pipeline run %s abandoned: %s", prun.id, reason)
        await self._repo.update_pipeline_run(
            prun.model_copy(
                update={
                    "status": "failed",
                    "sink_delivery": rows,
                    "dlq": [r for r in rows if SinkOutcome.from_dict(r).status == STATUS_FAILED],
                    "error_type": error_type,
                    "error_message": reason,
                    "finished_at": datetime.now(UTC),
                    # Stop claiming a run we have finished with.
                    "next_reconcile_at": None,
                }
            )
        )


__all__ = [
    "ERROR_EXHAUSTED",
    "ERROR_NO_SOURCE",
    "TERMINAL_RUN_STATUSES",
    "PipelineStallReconciler",
]

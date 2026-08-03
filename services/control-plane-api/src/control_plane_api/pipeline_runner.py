"""Starting a pipeline run, independent of what triggered it (P3).

``docs/connectors/pipelines.md`` §3.1 gives a pipeline three triggers —
**manual** (``POST /v1/pipelines/{id}:run``), **schedule** (a cron/interval
elapses) and **event** (a matching envelope arrives). Only the first is an
HTTP request, so the logic that actually starts a run cannot live in the
router: a scheduler tick and a Kafka consumer have no ``Request``, no caller
token and no way to raise ``HTTPException``.

This module owns that logic once. :func:`start_pipeline_run` takes an
already-resolved pipeline (the caller does the lookups, because how a
missing row is reported differs per transport — 404 for the router, a log
line for a background trigger) and returns the persisted
:class:`PipelineRunRecord`.

One shape for all three triggers
--------------------------------
Every pipeline run gets exactly **one source** :class:`RunRecord`, so the
console's Runs page, the ``pipeline_run_id`` back-link and the P2 fan-out
work the same way no matter what fired it. The triggers differ only in where
that run's records come from:

* **manual / schedule** — dispatch the source capability to the runtime
  plane and return while the run is still ``pending``. Completion arrives
  asynchronously and drives the fan-out (:mod:`pipeline_sinks`).
* **event** — for an event trigger *the event is the source records*
  (pipelines.md §3.2). There is nothing to dispatch, so the run is born
  already ``succeeded`` with the envelope's records and the fan-out runs
  inline. Synthesising the run rather than special-casing the sink path
  means an event-driven pipeline is observable exactly like a scheduled
  one, and P2 needed no changes to support it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from control_plane_api.pipeline_sinks import apply_fan_out
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import NotFoundError

logger = logging.getLogger(__name__)

#: Returns the runtime plane's own run id for a dispatched run (or ``None``
#: when the runtime is unreachable / not configured, which is the local-dev
#: case). Kept as a callable so this module never imports an HTTP client:
#: the router passes a closure over the caller's request, the schedule
#: trigger one over its own client and service token.
Dispatcher = Callable[[RunRecord], Awaitable[str | None]]


def effective_capability(
    source: dict[str, Any], instance: ConnectorInstanceRecord
) -> str | None:
    """The capability a run should execute, or ``None`` if undetermined.

    The pipeline's source may name one explicitly; otherwise the connection's
    ``default_capability`` stands in. Returning ``None`` rather than raising
    keeps this usable from both the router (400) and a trigger (skip + log).
    """

    return source.get("capability") or instance.default_capability or None


def _pending_deliveries(pipeline: PipelineRecord) -> list[dict[str, Any]]:
    """Per-sink rows recording that nothing has been delivered yet."""

    return [
        {
            "sink": s.get("sink_type"),
            "sink_type": s.get("sink_type"),
            "status": "pending",
        }
        for s in pipeline.sinks
    ]


async def start_pipeline_run(
    repo: Any,
    pipeline: PipelineRecord,
    *,
    instance: ConnectorInstanceRecord,
    capability: str,
    trigger_type: str,
    inline_records: list[dict[str, Any]] | None = None,
    dispatch: Dispatcher | None = None,
    sink_resolver: Any = None,
    trigger_key: str | None = None,
) -> PipelineRunRecord:
    """Create a pipeline run and either dispatch its source or fan out now.

    ``inline_records`` selects the mode: ``None`` dispatches the source
    capability through *dispatch* (manual / schedule), while a list — even an
    empty one — means the caller already holds the records and the run is
    completed and fanned out inline (event). An empty list is still a real
    run: the fan-out records ``skipped`` per sink, which is the honest
    outcome and keeps a no-op event visible instead of silently dropped.

    ``trigger_key`` identifies *what fired this*, and is unique per pipeline, so
    a retried trigger raises :class:`DuplicateError` from the run insert instead
    of producing a second run. The automatic triggers pass it (an event's
    envelope id, a schedule's consumed due-time) because both of their lanes can
    legitimately deliver the same trigger twice; manual runs leave it ``None``,
    where a human asking twice means twice.
    """

    # The pipeline run is created *first* so the source run can carry the
    # ``pipeline_run_id`` back-link the fan-out keys off. Its ``run_ids`` is
    # filled in below, once the source run has an id.
    prun = PipelineRunRecord(
        pipeline_id=pipeline.id,
        tenant_id=pipeline.tenant_id,
        trigger_type=trigger_type,
        status="running",
        sink_delivery=_pending_deliveries(pipeline),
        trigger_key=trigger_key,
    )
    inline = inline_records is not None
    run = RunRecord(
        tenant_id=instance.tenant_id,
        instance_id=instance.id,
        capability=capability,
        input=dict(pipeline.source.get("input") or {}),
        pipeline_run_id=prun.id,
        **(
            {
                "status": "succeeded",
                "records": list(inline_records or []),
                "finished_at": datetime.now(UTC),
            }
            if inline
            else {}
        ),
    )
    prun = prun.model_copy(update={"run_ids": [run.id]})
    await repo.create_pipeline_run(prun)
    await repo.create_run(run)

    if inline:
        # The records are already in hand, so drive the P2 fan-out directly
        # rather than waiting for a completion that will never arrive.
        await apply_fan_out(repo, sink_resolver, run)
        refreshed = await repo.get_pipeline_run(prun.id)
        return refreshed or prun

    if dispatch is not None:
        external_run_id = await dispatch(run)
        if external_run_id:
            # Re-read before patching. The results consumer shares this
            # process and a fast run can complete before dispatch even
            # returns; writing back the copy created above would reset it to
            # ``pending``, and a completion lost that way takes the fan-out
            # with it — the run would sit "running" forever with its sinks
            # never delivered.
            fresh = await repo.get_run(run.id)
            if fresh is not None and fresh.status in {"pending", "running"}:
                with suppress(NotFoundError):  # pragma: no cover - race on delete
                    await repo.update_run(
                        fresh.model_copy(
                            update={"external_run_id": str(external_run_id)}
                        )
                    )
    return prun


__all__ = [
    "Dispatcher",
    "effective_capability",
    "start_pipeline_run",
]

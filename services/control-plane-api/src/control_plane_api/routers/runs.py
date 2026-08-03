"""Runs router (Phase B of the web-console API plan).

The console shows a `Runs` page that lists every dispatched capability
run (paginated, filterable by instance / status), lets the operator
inspect a single run's records + error trail, and streams live status
updates through Server-Sent Events (SSE).

Design notes
------------

1. **Storage lives on control-plane.** ``RunRecord`` rows are written by
   :mod:`routers.connectors` on ``:execute``; northbound-rest's own
   in-memory ``RunRegistry`` still owns idempotency-key replays but
   the console-facing history sits here.
2. **Cursor pagination.** The list endpoint returns
   ``{items, next_cursor}`` where ``next_cursor`` is the ``id`` of the
   last item on the page — matches the shipped ``/v1/audit`` shape
   and Web_page.md's design invariant.
3. **SSE, not websockets.** ``GET /v1/runs/{id}/events`` emits
   ``text/event-stream`` frames. Each frame is a JSON snapshot of the
   run, one per status transition. The stream terminates when the
   run reaches a terminal status (``succeeded`` / ``failed`` /
   ``cancelled``) or after ``max_seconds`` — whichever comes first.
4. **Two creation lanes.** Connector *capability* runs are created by
   :mod:`routers.connectors` on ``:execute`` and finalized by the Kafka
   run-results consumer. Runs from planes that own their own
   orchestration — today the ingestion worker on Temporal — are recorded
   here via ``POST /v1/runs`` (upsert) and finalized via
   ``PATCH /v1/runs/{id}``. Both lanes land in the same store, so the
   console's Runs page is the single pane for every run.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from control_plane_api.authz import ScopedTenantDep
from control_plane_api.deps import RepoDep
from control_plane_api.http_errors import BAD_REQUEST, NOT_FOUND, merge
from control_plane_api.pipeline_sinks import apply_fan_out
from control_plane_api.records import RunRecord
from control_plane_api.repository import NotFoundError
from control_plane_api.schemas import (
    RunCreateIn,
    RunDetail,
    RunOut,
    RunPage,
    RunPatchIn,
)

router = APIRouter(prefix="/v1/runs", tags=["runs"])


# ---------------------------------------------------------------------------
# List + detail
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=RunPage,
    summary="List runs (cursor-paginated)",
)
async def list_runs(
    repo: RepoDep,
    tenant_id: ScopedTenantDep,
    instance_id: str | None = None,
    run_status: str | None = Query(default=None, alias="status"),
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> RunPage:
    """Return one page of runs.

    ``cursor`` is opaque — the console re-submits it as-is to advance;
    pass ``None`` on the first page.
    """

    items, next_cursor = await repo.list_runs(
        tenant_id=tenant_id,
        instance_id=instance_id,
        status=run_status,
        cursor=cursor,
        limit=limit,
    )
    return RunPage(
        items=[_to_out(r) for r in items],
        next_cursor=next_cursor,
    )


@router.get(
    "/{run_id}",
    response_model=RunDetail,
    responses=merge(NOT_FOUND),
    summary="Get a run (detail view)",
)
async def get_run(run_id: str, repo: RepoDep) -> RunDetail:
    run = await repo.get_run(run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="run not found")
    return _to_detail(run)


# ---------------------------------------------------------------------------
# Record / finalize (externally-driven runs, e.g. ingestion Temporal backfills)
# ---------------------------------------------------------------------------


@router.post(
    "",
    response_model=RunOut,
    status_code=status.HTTP_200_OK,
    responses=merge(BAD_REQUEST),
    summary="Record (upsert) a run",
)
async def record_run(body: RunCreateIn, repo: RepoDep) -> RunOut:
    """Create — or, when ``id`` already exists, update — a run row.

    This is the entry point for a plane that owns its own orchestration and so
    never flows through ``:execute`` — today the ingestion worker on Temporal.
    Upsert semantics keep a crash-and-resume backfill to ONE row: each activity
    attempt re-reports ``running`` under the same deterministic id.
    """

    existing = await repo.get_run(body.id) if body.id else None
    if existing is not None:
        updated = existing.model_copy(
            update={
                "status": body.status,
                "attempts": body.attempts,
                "external_run_id": body.external_run_id
                or existing.external_run_id,
                "input": dict(body.input) or existing.input,
            }
        )
        saved = await repo.update_run(updated)
        return RunOut.model_validate(saved, from_attributes=True)

    record = RunRecord(
        **({"id": body.id} if body.id else {}),
        tenant_id=body.tenant_id,
        instance_id=body.instance_id,
        capability=body.capability,
        status=body.status,
        idempotency_key=body.idempotency_key,
        external_run_id=body.external_run_id,
        attempts=body.attempts,
        input=dict(body.input),
    )
    created = await repo.create_run(record)
    return RunOut.model_validate(created, from_attributes=True)


@router.patch(
    "/{run_id}",
    response_model=RunOut,
    responses=merge(BAD_REQUEST, NOT_FOUND),
    summary="Update / finalize a run",
)
async def patch_run(
    run_id: str, body: RunPatchIn, repo: RepoDep, request: Request
) -> RunOut:
    """Advance or finalize a run (status, counts, error, finished_at).

    Reaching a terminal status without an explicit ``finished_at`` stamps one
    now so the console's Duration column resolves.

    Finalizing here also fans a *pipeline* source run out to its sinks, the
    same as the Kafka results consumer does for the other lane (Pipeline
    plane P2). Without it, a pipeline whose source is orchestrated elsewhere
    — the ingestion worker on Temporal finalizes through this endpoint —
    would leave every delivery ``pending`` forever.
    """

    run = await repo.get_run(run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="run not found")

    updates: dict[str, object] = {}
    if body.status is not None:
        updates["status"] = body.status
    if body.attempts is not None:
        updates["attempts"] = body.attempts
    if body.external_run_id is not None:
        updates["external_run_id"] = body.external_run_id
    if body.records is not None:
        updates["records"] = list(body.records)
    if body.error_type is not None:
        updates["error_type"] = body.error_type
    if body.error_message is not None:
        updates["error_message"] = body.error_message
    if body.finished_at is not None:
        updates["finished_at"] = body.finished_at
    elif body.status in _TERMINAL and run.finished_at is None:
        updates["finished_at"] = datetime.now(UTC)

    try:
        saved = await repo.update_run(run.model_copy(update=updates))
    except NotFoundError:  # pragma: no cover - race on concurrent delete
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="run not found"
        ) from None

    if saved.status in _TERMINAL:
        await apply_fan_out(
            repo, getattr(request.app.state, "sink_resolver", None), saved
        )
    return RunOut.model_validate(saved, from_attributes=True)


# ---------------------------------------------------------------------------
# SSE events stream
# ---------------------------------------------------------------------------


# Terminal states end the SSE stream. Kept as a set literal so the
# check is O(1) per poll and adding a state later is one edit.
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


@router.get(
    "/{run_id}/events",
    responses=merge(NOT_FOUND),
    summary="Live event stream for a run (text/event-stream)",
)
async def stream_run_events(
    run_id: str,
    repo: RepoDep,
    poll_interval_seconds: float = Query(default=1.0, ge=0.1, le=10.0),
    max_seconds: int = Query(default=300, ge=1, le=3600),
) -> StreamingResponse:
    """Emit one SSE event per status change until the run terminates.

    The stream is polled from the repository so this endpoint is
    backend-agnostic: any backend that implements ``get_run`` works
    without a separate pub/sub topic. When the runtime plane grows a
    bus subject for run transitions, we can flip to a push model
    without changing the wire format.
    """

    # Fail fast if the run doesn't exist so the console sees a 404
    # before opening a stream that would immediately close.
    initial = await repo.get_run(run_id)
    if initial is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="run not found")

    async def _events() -> AsyncIterator[bytes]:
        # Emit the current snapshot immediately so the client has
        # something to render on first paint.
        last_status = initial.status
        yield _sse_frame(initial)

        started = 0.0
        while started < max_seconds:
            await asyncio.sleep(poll_interval_seconds)
            started += poll_interval_seconds
            run = await repo.get_run(run_id)
            if run is None:
                # Row was deleted mid-stream — send a synthetic
                # ``gone`` event and stop.
                yield b'event: gone\ndata: {"run_id": "' + run_id.encode() + b'"}\n\n'
                return
            if run.status != last_status:
                last_status = run.status
                yield _sse_frame(run)
            if run.status in _TERMINAL:
                return
        # Timed out; send a marker so the client knows to reconnect
        # if it still cares.
        yield b'event: timeout\ndata: {"reason": "max_seconds"}\n\n'

    return StreamingResponse(
        _events(),
        media_type="text/event-stream",
        headers={
            # Nginx / reverse proxies should not buffer the stream.
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_out(run: RunRecord) -> dict[str, object]:
    """Project a ``RunRecord`` to the ``RunOut`` wire shape.

    Kept as a dict so ``RunPage.items`` doesn't force a re-validation
    round-trip through the Pydantic model — FastAPI serialises the
    dict directly against the response_model schema.
    """

    return {
        "id": run.id,
        "tenant_id": run.tenant_id,
        "instance_id": run.instance_id,
        "capability": run.capability,
        "status": run.status,
        "external_run_id": run.external_run_id,
        "idempotency_key": run.idempotency_key,
        "attempts": run.attempts,
        "error_type": run.error_type,
        "error_message": run.error_message,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def _to_detail(run: RunRecord) -> RunDetail:
    """Full projection including ``input`` + collected ``records``."""

    return RunDetail(
        id=run.id,
        tenant_id=run.tenant_id,
        instance_id=run.instance_id,
        capability=run.capability,
        status=run.status,
        external_run_id=run.external_run_id,
        idempotency_key=run.idempotency_key,
        attempts=run.attempts,
        error_type=run.error_type,
        error_message=run.error_message,
        started_at=run.started_at,
        finished_at=run.finished_at,
        input=run.input,
        records=run.records,
    )


def _sse_frame(run: RunRecord) -> bytes:
    """Encode one SSE ``data:`` frame from a run snapshot."""

    payload = _to_out(run)
    # ``default=str`` handles datetime serialisation without pulling
    # in Pydantic on the hot path.
    return b"data: " + json.dumps(payload, default=str).encode() + b"\n\n"


__all__ = ["router"]

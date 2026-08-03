"""FastAPI admin surface for dlq-replay.

Endpoints:

- ``GET  /v1/dlq``                  list entries (filter by tenant/connector/status)
- ``GET  /v1/dlq/{id}``             fetch one entry
- ``POST /v1/dlq/{id}/replay``      re-emit onto ``cf.runs.{connector}``
- ``POST /v1/dlq/{id}/discard``     mark an entry as discarded
- ``GET  /v1/dlq/healthz``          liveness
- ``GET  /v1/dlq/stats``            aggregate counts by status

The service is idempotent under repeated replays: each call mints a
new run_id and increments ``replay_count`` on the entry, so an operator
who accidentally double-clicks doesn't end up losing the ability to
replay again.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from cf_http import install_problem_detail_handler
from cf_telemetry import (
    configure as configure_telemetry,
    install_asgi_middleware,
    make_metrics_asgi_app,
)
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from dlq_replay.models import DLQEntry, DLQStatus, ReplayOutcome
from dlq_replay.replay import RunEmitter, build_replay_request, in_memory_emitter
from dlq_replay.settings import Settings
from dlq_replay.store import DLQStore, InMemoryDLQStore


class DiscardRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


class BulkReplayRequest(BaseModel):
    """Body for :meth:`bulk_replay`.

    Callers pick entries either by explicit id list (``ids``) or by
    filter tuple; the router refuses if both are set to avoid a
    surprise merge. ``limit`` bounds a filter-driven request so a
    console operator can't accidentally replay 10k pending entries.
    """

    ids: list[str] | None = Field(default=None, max_length=1000)
    tenant: str | None = None
    connector: str | None = None
    limit: int = Field(default=100, ge=1, le=1000)


class BulkReplayOutcome(BaseModel):
    requested: int
    replayed: int
    skipped: int
    errors: list[dict[str, str]] = Field(default_factory=list)
    replay_run_ids: list[str] = Field(default_factory=list)


class StatsResponse(BaseModel):
    total: int
    pending: int
    replayed: int
    discarded: int


class HealthResponse(BaseModel):
    status: str
    store: str
    size: int


def create_app(
    *,
    settings: Settings | None = None,
    store: DLQStore | None = None,
    emitter: RunEmitter | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    # ``store`` and ``emitter`` are DI'd so tests can share a store
    # between the ingest side (Kafka consumer or direct ingest) and
    # the admin app.
    engine = None
    if store is None:
        if settings.database_url:
            # Lazy import: the SQL backend (and its driver) is an
            # optional extra. Only reach for it when a URL is configured
            # so the in-memory path never needs SQLAlchemy installed.
            from dlq_replay.db.store import build_sql_store

            store, engine = build_sql_store(settings.database_url)
        else:
            store = InMemoryDLQStore(capacity=settings.store_capacity)
    emitter = emitter if emitter is not None else in_memory_emitter()

    configure_telemetry("dlq-replay")

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:  # pragma: no cover
        """Dispose the SQL engine on shutdown (no-op for the in-memory store)."""
        try:
            yield
        finally:
            if engine is not None:
                await engine.dispose()

    app = FastAPI(
        title="dlq-replay",
        version="0.1.0",
        description="Inspect, replay, and discard DLQ entries.",
        lifespan=_lifespan,
    )
    app.state.store = store
    app.state.emitter = emitter
    app.state.settings = settings
    app.state.engine = engine

    def get_store(request: Request) -> DLQStore:
        return request.app.state.store  # type: ignore[no-any-return]

    def get_emitter(request: Request) -> RunEmitter:
        return request.app.state.emitter  # type: ignore[no-any-return]

    # ------------------------------------------------------- health/stats

    @app.get("/v1/dlq/healthz", response_model=HealthResponse)
    async def healthz(
        store: DLQStore = Depends(get_store),  # noqa: B008
    ) -> HealthResponse:
        return HealthResponse(
            status="ok",
            store=type(store).__name__,
            size=await store.size(),
        )

    @app.get("/v1/dlq/stats", response_model=StatsResponse)
    async def stats(
        store: DLQStore = Depends(get_store),  # noqa: B008
    ) -> StatsResponse:
        # A dedicated ``count_by_status`` on the store would be faster
        # for a real backend; the in-memory store is small enough that
        # a linear scan is fine and keeps the Protocol minimal.
        entries = await store.list(limit=1_000_000)
        pending = sum(1 for e in entries if e.status is DLQStatus.PENDING)
        replayed = sum(1 for e in entries if e.status is DLQStatus.REPLAYED)
        discarded = sum(1 for e in entries if e.status is DLQStatus.DISCARDED)
        return StatsResponse(
            total=len(entries),
            pending=pending,
            replayed=replayed,
            discarded=discarded,
        )

    # ------------------------------------------------------- list / read

    @app.get("/v1/dlq", response_model=list[DLQEntry])
    async def list_entries(
        tenant: str | None = Query(default=None),
        connector: str | None = Query(default=None),
        status_filter: DLQStatus | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=1000),
        store: DLQStore = Depends(get_store),  # noqa: B008
    ) -> list[DLQEntry]:
        return await store.list(
            tenant=tenant,
            connector=connector,
            status=status_filter,
            limit=limit,
        )

    @app.get("/v1/dlq/{entry_id}", response_model=DLQEntry)
    async def get_entry(
        entry_id: str,
        store: DLQStore = Depends(get_store),  # noqa: B008
    ) -> DLQEntry:
        entry = await store.get(entry_id)
        if entry is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return entry

    # ------------------------------------------------------- replay / discard

    @app.post(
        "/v1/dlq/{entry_id}/replay",
        response_model=ReplayOutcome,
    )
    async def replay(
        entry_id: str,
        store: DLQStore = Depends(get_store),  # noqa: B008
        emitter: RunEmitter = Depends(get_emitter),  # noqa: B008
    ) -> ReplayOutcome:
        entry = await store.get(entry_id)
        if entry is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        if entry.status is DLQStatus.DISCARDED:
            # Discard is a soft delete — refuse to replay something an
            # operator explicitly gave up on, unless they un-discard first.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": "entry_discarded",
                    "message": "entry was discarded; cannot replay",
                },
            )
        new_request = build_replay_request(entry.request)
        await emitter.emit(new_request, replay_of=entry.id)
        now = datetime.now(UTC)
        entry.replay_count += 1
        entry.replay_run_id = new_request.run_id
        entry.replayed_at = now
        entry.status = DLQStatus.REPLAYED
        await store.update(entry)
        return ReplayOutcome(
            id=entry.id,
            replay_run_id=new_request.run_id,
            replay_count=entry.replay_count,
            replayed_at=now,
        )

    @app.post(
        "/v1/dlq/{entry_id}/discard",
        response_model=DLQEntry,
    )
    async def discard(
        entry_id: str,
        body: DiscardRequest,
        store: DLQStore = Depends(get_store),  # noqa: B008
    ) -> DLQEntry:
        entry = await store.get(entry_id)
        if entry is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        entry.status = DLQStatus.DISCARDED
        entry.discarded_at = datetime.now(UTC)
        entry.discard_reason = body.reason
        await store.update(entry)
        return entry

    # ------------------------------------------------------- bulk replay (Phase B)
    #
    # Web_page.md's "DLQ browser" needs a way to replay a batch of
    # poison records in one call and stream progress back so the
    # console can show a live counter. Two endpoints:
    #
    # * ``POST /v1/dlq:replay``      — fire-and-return
    # * ``GET  /v1/dlq:replay/events``— SSE progress on the last call
    #
    # The last-call approach is deliberate: we hold a small ring of
    # recent bulk-replay outcomes on ``app.state`` so a fresh console
    # tab can subscribe without needing a job id. When a persistent
    # job store lands (Phase C), we key by job id instead.

    app.state.recent_bulk_replays = []  # list[BulkReplayOutcome]

    async def _do_replay_one(
        entry: DLQEntry,
        store: DLQStore,
        emitter: RunEmitter,
    ) -> str:
        """Replay a single entry and return the new ``run_id``.

        Raises ``ValueError`` when the entry is discarded so the bulk
        path can record a skip without stopping the batch.
        """
        if entry.status is DLQStatus.DISCARDED:
            raise ValueError("discarded")
        new_request = build_replay_request(entry.request)
        await emitter.emit(new_request, replay_of=entry.id)
        now = datetime.now(UTC)
        entry.replay_count += 1
        entry.replay_run_id = new_request.run_id
        entry.replayed_at = now
        entry.status = DLQStatus.REPLAYED
        await store.update(entry)
        return new_request.run_id

    @app.post("/v1/dlq:replay", response_model=BulkReplayOutcome)
    async def bulk_replay(
        body: BulkReplayRequest,
        store: DLQStore = Depends(get_store),  # noqa: B008
        emitter: RunEmitter = Depends(get_emitter),  # noqa: B008
    ) -> BulkReplayOutcome:
        if body.ids is not None and (body.tenant or body.connector):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="pass either 'ids' or a filter tuple, not both",
            )

        # Resolve the entry set.
        candidates: list[DLQEntry] = []
        if body.ids is not None:
            for eid in body.ids:
                entry = await store.get(eid)
                if entry is not None:
                    candidates.append(entry)
        else:
            candidates = await store.list(
                tenant=body.tenant,
                connector=body.connector,
                status=DLQStatus.PENDING,
                limit=body.limit,
            )

        replayed_ids: list[str] = []
        errors: list[dict[str, str]] = []
        skipped = 0
        for entry in candidates:
            try:
                run_id = await _do_replay_one(entry, store, emitter)
            except ValueError as exc:
                skipped += 1
                errors.append({"entry_id": entry.id, "reason": str(exc)})
                continue
            replayed_ids.append(run_id)

        outcome = BulkReplayOutcome(
            requested=len(candidates),
            replayed=len(replayed_ids),
            skipped=skipped,
            errors=errors,
            replay_run_ids=replayed_ids,
        )
        # Keep the last 32 outcomes for the SSE endpoint. A ring bounds
        # memory without needing a real job store.
        recent: list[BulkReplayOutcome] = app.state.recent_bulk_replays
        recent.append(outcome)
        del recent[:-32]
        return outcome

    @app.get("/v1/dlq:replay/events")
    async def bulk_replay_events(request: Request) -> StreamingResponse:
        """Emit an SSE frame for each recent bulk-replay outcome.

        Kept intentionally simple: one snapshot of
        ``app.state.recent_bulk_replays`` per second while the client
        stays connected, ending after 300 seconds so an abandoned tab
        eventually releases the connection. Every frame carries the
        full ring so a fresh subscriber sees history without needing
        a resume cursor.
        """
        import asyncio as _asyncio
        import json as _json

        # Query params let a test bound the loop tightly; default 300s
        # matches the production ceiling.
        max_frames = int(request.query_params.get("max_frames", "300"))
        poll_interval = float(request.query_params.get("poll_interval_seconds", "1.0"))

        async def _iter():
            for _ in range(max_frames):
                if await request.is_disconnected():
                    return
                payload = [o.model_dump(mode="json") for o in app.state.recent_bulk_replays]
                yield f"data: {_json.dumps(payload)}\n\n".encode()
                await _asyncio.sleep(poll_interval)

        return StreamingResponse(
            _iter(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    # Every non-2xx response is rewritten to the shared
    # ``ProblemDetail`` shape so satellite errors look like control-plane
    # errors on the console gateway.
    install_problem_detail_handler(app)

    install_asgi_middleware(app, service_name="dlq-replay")
    metrics_app = make_metrics_asgi_app()
    if metrics_app is not None:  # pragma: no cover - only when prom is installed
        app.mount("/metrics", metrics_app)

    return app


__all__ = [
    "DiscardRequest",
    "HealthResponse",
    "StatsResponse",
    "create_app",
]
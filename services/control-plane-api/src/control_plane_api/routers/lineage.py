"""Lineage router (Phase D of the web-console API plan).

Web_page.md §4 asks for:

* ``GET  /v1/lineage?dataset=…``          -- resolve upstream/downstream.
* ``GET  /v1/lineage/{resource}/{id}``    -- one-hop lineage for a node.
* ``POST /v1/lineage/events``             -- ingest an OpenLineage event.

Design
------
This is the console's read-side view of dataset lineage. Ingestion is
push-based: connectors and the runtime plane POST OpenLineage-shaped
events to the gateway, which persists them in an in-memory *Lineage
collector* keyed by ``(namespace, name)``.

An event is:

    LineageEvent = {
        id, event_type: START|COMPLETE|ABORT,
        job: {namespace, name},
        run: {run_id},
        inputs:  [{namespace, name}, ...],
        outputs: [{namespace, name}, ...],
        producer, event_time,
    }

Queries:

* ``GET /v1/lineage?dataset=ns:name`` -- returns
  ``{node, upstream:[...], downstream:[...]}`` one hop away. Deep
  traversal is a future concern; one hop is enough for the console's
  panel view.
* ``GET /v1/lineage/{resource}/{id}`` -- for ``resource=run``, returns
  the inputs+outputs of that run; for ``resource=dataset``, alias for
  the query above with ``dataset=id``.

Storage is in-memory on ``app.state.lineage_collector``. Durable
storage lives in a follow-up (proper OpenLineage/Marquez integration).
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, NOT_FOUND, merge

router = APIRouter(prefix="/v1/lineage", tags=["lineage"])


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


_NS_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_\-]{0,63}$"
_NAME_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_./\-]{0,255}$"
_EVENT_TYPES = ("START", "COMPLETE", "ABORT")


class DatasetRef(BaseModel):
    """A ``(namespace, name)`` pair identifying a dataset or job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(..., pattern=_NS_PATTERN)
    name: str = Field(..., pattern=_NAME_PATTERN)

    @property
    def key(self) -> str:
        return f"{self.namespace}:{self.name}"


class LineageEventRecord(BaseModel):
    """One OpenLineage-shaped event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: Literal["START", "COMPLETE", "ABORT"] = "COMPLETE"
    event_time: datetime = Field(default_factory=lambda: datetime.now(UTC))
    job: DatasetRef
    run_id: str
    inputs: tuple[DatasetRef, ...] = ()
    outputs: tuple[DatasetRef, ...] = ()
    producer: str = "cf-runtime"


class LineageCollector:
    """Async-safe, in-process lineage collector.

    Indexes events three ways so queries are O(1) per hop:

    * ``_by_dataset_upstream[k]``   -- events that *produced* dataset k
      (its inputs are the k's upstream datasets).
    * ``_by_dataset_downstream[k]`` -- events that *consumed* k as input
      (their outputs are k's downstream datasets).
    * ``_by_run[run_id]``           -- events for a single run.

    Bounded at ``max_events``: once the ring is full the oldest 10% is
    dropped to amortise eviction, matching the DLP finding ring.
    """

    def __init__(self, *, max_events: int = 50_000) -> None:
        self._events: list[LineageEventRecord] = []
        self._by_dataset_upstream: dict[str, list[str]] = defaultdict(list)
        self._by_dataset_downstream: dict[str, list[str]] = defaultdict(list)
        self._by_run: dict[str, list[str]] = defaultdict(list)
        self._by_id: dict[str, LineageEventRecord] = {}
        self._lock = Lock()
        self._max_events = max_events

    async def record(self, event: LineageEventRecord) -> LineageEventRecord:
        async with self._lock:
            self._events.append(event)
            self._by_id[event.id] = event
            self._by_run[event.run_id].append(event.id)
            for out in event.outputs:
                self._by_dataset_upstream[out.key].append(event.id)
            for inp in event.inputs:
                self._by_dataset_downstream[inp.key].append(event.id)
            if len(self._events) > self._max_events:
                self._evict_locked()
            return event

    def _evict_locked(self) -> None:
        # Drop the oldest 10% in bulk, then rebuild indices.
        cutoff = len(self._events) - int(self._max_events * 0.9)
        dropped = self._events[:cutoff]
        self._events = self._events[cutoff:]
        for ev in dropped:
            self._by_id.pop(ev.id, None)
        # Rebuild indices from scratch (cheap: at most max_events rows).
        self._by_dataset_upstream.clear()
        self._by_dataset_downstream.clear()
        self._by_run.clear()
        for ev in self._events:
            self._by_run[ev.run_id].append(ev.id)
            for out in ev.outputs:
                self._by_dataset_upstream[out.key].append(ev.id)
            for inp in ev.inputs:
                self._by_dataset_downstream[inp.key].append(ev.id)

    async def one_hop(self, dataset: DatasetRef) -> dict[str, list[DatasetRef]]:
        """Return one-hop upstream/downstream neighbours of ``dataset``.

        * ``upstream``   -- inputs of events that produced ``dataset``.
        * ``downstream`` -- outputs of events that consumed ``dataset``.

        Uses a set-of-keys to dedupe (multiple events can produce the
        same dataset). Deterministic order by ``(namespace, name)``.
        """

        k = dataset.key
        up_ids = list(self._by_dataset_upstream.get(k, []))
        down_ids = list(self._by_dataset_downstream.get(k, []))

        up: dict[str, DatasetRef] = {}
        for eid in up_ids:
            ev = self._by_id.get(eid)
            if ev is None:
                continue
            for inp in ev.inputs:
                up.setdefault(inp.key, inp)

        down: dict[str, DatasetRef] = {}
        for eid in down_ids:
            ev = self._by_id.get(eid)
            if ev is None:
                continue
            for out in ev.outputs:
                down.setdefault(out.key, out)

        return {
            "upstream": sorted(up.values(), key=lambda r: (r.namespace, r.name)),
            "downstream": sorted(
                down.values(), key=lambda r: (r.namespace, r.name)
            ),
        }

    async def for_run(self, run_id: str) -> dict[str, list[DatasetRef]]:
        """Return the aggregated inputs+outputs seen for ``run_id``.

        Union across all events for that run, so a run with multiple
        START/COMPLETE cycles collapses to the full set of datasets it
        touched.
        """

        inputs: dict[str, DatasetRef] = {}
        outputs: dict[str, DatasetRef] = {}
        for eid in self._by_run.get(run_id, []):
            ev = self._by_id.get(eid)
            if ev is None:
                continue
            for inp in ev.inputs:
                inputs.setdefault(inp.key, inp)
            for out in ev.outputs:
                outputs.setdefault(out.key, out)
        return {
            "inputs": sorted(inputs.values(), key=lambda r: (r.namespace, r.name)),
            "outputs": sorted(outputs.values(), key=lambda r: (r.namespace, r.name)),
        }

    async def events_for_run(self, run_id: str) -> list[LineageEventRecord]:
        return [
            self._by_id[eid]
            for eid in self._by_run.get(run_id, [])
            if eid in self._by_id
        ]


def _get_collector(request: Request) -> LineageCollector:
    coll: LineageCollector | None = getattr(
        request.app.state, "lineage_collector", None
    )
    if coll is None:
        coll = LineageCollector()
        request.app.state.lineage_collector = coll
    return coll


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class LineageEventCreate(BaseModel):
    """Body for ``POST /v1/lineage/events``.

    Loose subset of the OpenLineage spec: only the fields we need for
    the console's panel view. Extra fields on the wire are rejected so
    a mistyped ``inputs_`` key doesn't silently disappear.
    """

    model_config = ConfigDict(extra="forbid")

    event_type: Literal["START", "COMPLETE", "ABORT"] = "COMPLETE"
    event_time: datetime | None = Field(default=None, strict=True)
    job: DatasetRef
    run_id: str = Field(..., min_length=1, max_length=128)
    inputs: list[DatasetRef] = Field(default_factory=list)
    outputs: list[DatasetRef] = Field(default_factory=list)
    producer: str = Field(default="cf-runtime", min_length=1, max_length=128)


class DatasetRefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    namespace: str
    name: str


class LineageEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    event_type: str
    event_time: datetime
    job: DatasetRefOut
    run_id: str
    inputs: list[DatasetRefOut]
    outputs: list[DatasetRefOut]
    producer: str


class LineageQueryOut(BaseModel):
    """Response for ``GET /v1/lineage?dataset=`` and
    ``GET /v1/lineage/dataset/{id}``.
    """

    model_config = ConfigDict(extra="forbid")

    node: DatasetRefOut
    upstream: list[DatasetRefOut]
    downstream: list[DatasetRefOut]


class LineageRunOut(BaseModel):
    """Response for ``GET /v1/lineage/run/{id}``."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    inputs: list[DatasetRefOut]
    outputs: list[DatasetRefOut]
    events: list[LineageEventOut]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_dataset_arg(dataset: str) -> DatasetRef:
    """Parse a ``ns:name`` query-string argument into a ref.

    We accept the compact ``ns:name`` form because putting a full
    ``?namespace=&name=`` on every query URL is verbose and the console
    already stores refs as opaque strings.
    """

    if ":" not in dataset:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="dataset must be in 'namespace:name' form",
        )
    namespace, _, name = dataset.partition(":")
    try:
        return DatasetRef(namespace=namespace, name=name)
    except Exception as exc:  # noqa: BLE001 -- surface pydantic ValidationError as 400
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid dataset ref {dataset!r}: {exc}",
        ) from exc


def _ref_out(ref: DatasetRef) -> DatasetRefOut:
    return DatasetRefOut(namespace=ref.namespace, name=ref.name)


def _event_out(ev: LineageEventRecord) -> LineageEventOut:
    return LineageEventOut(
        id=ev.id,
        event_type=ev.event_type,
        event_time=ev.event_time,
        job=_ref_out(ev.job),
        run_id=ev.run_id,
        inputs=[_ref_out(r) for r in ev.inputs],
        outputs=[_ref_out(r) for r in ev.outputs],
        producer=ev.producer,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=LineageQueryOut,
    responses=merge(BAD_REQUEST, NOT_FOUND),
    summary="One-hop lineage for a dataset",
)
async def query_lineage(
    request: Request,
    dataset: str = Query(..., description="Dataset ref in 'namespace:name' form"),
) -> LineageQueryOut:
    """Return the one-hop upstream + downstream neighbours of ``dataset``.

    Returns 404 if the dataset has no recorded events on either side --
    the console distinguishes "unknown dataset" from "no lineage" by
    the 404 vs. empty-arrays response.
    """

    ref = _parse_dataset_arg(dataset)
    coll = _get_collector(request)
    hop = await coll.one_hop(ref)
    if not hop["upstream"] and not hop["downstream"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no lineage recorded for dataset {ref.key!r}",
        )
    return LineageQueryOut(
        node=_ref_out(ref),
        upstream=[_ref_out(r) for r in hop["upstream"]],
        downstream=[_ref_out(r) for r in hop["downstream"]],
    )


@router.get(
    "/dataset/{namespace}/{name:path}",
    response_model=LineageQueryOut,
    responses=merge(BAD_REQUEST, NOT_FOUND),
    summary="One-hop lineage for a dataset (path-style)",
)
async def get_dataset_lineage(
    namespace: str = Path(..., pattern=_NS_PATTERN),
    name: str = Path(..., min_length=1, max_length=256),
    *,
    request: Request,
) -> LineageQueryOut:
    """Path-style companion to ``GET /v1/lineage?dataset=``.

    ``name`` is declared as a ``:path`` converter so dataset names with
    ``/`` (e.g. ``warehouse/orders``) survive the route match.
    """

    try:
        ref = DatasetRef(namespace=namespace, name=name)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    coll = _get_collector(request)
    hop = await coll.one_hop(ref)
    if not hop["upstream"] and not hop["downstream"]:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no lineage recorded for dataset {ref.key!r}",
        )
    return LineageQueryOut(
        node=_ref_out(ref),
        upstream=[_ref_out(r) for r in hop["upstream"]],
        downstream=[_ref_out(r) for r in hop["downstream"]],
    )


@router.get(
    "/run/{run_id}",
    response_model=LineageRunOut,
    responses=NOT_FOUND,
    summary="Lineage aggregated for a run",
)
async def get_run_lineage(
    run_id: str = Path(..., min_length=1, max_length=128),
    *,
    request: Request,
) -> LineageRunOut:
    coll = _get_collector(request)
    agg = await coll.for_run(run_id)
    events = await coll.events_for_run(run_id)
    if not events:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"no lineage events recorded for run {run_id!r}",
        )
    return LineageRunOut(
        run_id=run_id,
        inputs=[_ref_out(r) for r in agg["inputs"]],
        outputs=[_ref_out(r) for r in agg["outputs"]],
        events=[_event_out(ev) for ev in events],
    )


@router.post(
    "/events",
    response_model=LineageEventOut,
    status_code=status.HTTP_201_CREATED,
    responses=BAD_REQUEST,
    summary="Ingest an OpenLineage event",
)
async def ingest_event(
    body: LineageEventCreate, request: Request
) -> LineageEventOut:
    """Record one lineage event into the collector.

    ``event_time`` defaults to *now* on the server side if the caller
    omits it -- runtime workers running in a slightly-skewed timezone
    shouldn't produce garbage timelines.
    """

    coll = _get_collector(request)
    ev = LineageEventRecord(
        event_type=body.event_type,
        event_time=body.event_time or datetime.now(UTC),
        job=body.job,
        run_id=body.run_id,
        inputs=tuple(body.inputs),
        outputs=tuple(body.outputs),
        producer=body.producer,
    )
    saved = await coll.record(ev)
    return _event_out(saved)


__all__: list[str] = [
    "DatasetRef",
    "LineageCollector",
    "LineageEventRecord",
    "router",
]

# Silence unused-import lint hints -- these are re-exported via __all__.
_ = Any
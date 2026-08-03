"""Quarantine router (Phase D of the web-console API plan).

Web_page.md §6 asks for a browseable quarantine bucket:

* ``GET  /v1/quarantine``                    -- list quarantined items.
* ``GET  /v1/quarantine/{id}``               -- read one entry.
* ``POST /v1/quarantine/{id}:release``       -- release back to normal flow.
* ``POST /v1/quarantine/{id}:purge``         -- delete for good.
* ``POST /v1/quarantine``                    -- INTERNAL: DLP / DLQ service
  pushes one entry per ``Action.REFUSE`` verdict or hard-poisoned record.

Design
------
Quarantine entries carry only the *evidence*, never the offending
payload:

    QuarantineEntry = {
        id, at,
        source: dlp|dlq|scanner,
        tenant?, run_id?, connector?,
        reason: str,             # human-readable
        data_classes: [...],     # from DLP verdict
        digest: sha256,          # of the redacted-out payload
        state: quarantined|released|purged,
        released_at?, released_by?,
        purged_at?, purged_by?,
    }

Two terminal states: ``released`` (audit trail preserved, record is
back in play) and ``purged`` (record erased). Both transitions write
an audit row via ``request.app.state.repository.append_audit`` when
one is wired -- test harnesses without a repository see the store
transition but no audit fan-out.

Storage is in-memory on ``app.state.quarantine_store``. Durable
storage lives in the ``quarantine_entry`` table (Phase D-durable).
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, CONFLICT, NOT_FOUND, merge

router = APIRouter(prefix="/v1/quarantine", tags=["quarantine"])


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


_SOURCE = ("dlp", "dlq", "scanner")
_STATE = ("quarantined", "released", "purged")

_TENANT_PATTERN = r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$"
_CONNECTOR_PATTERN = r"^[a-z][a-z0-9_\-]{0,126}[a-z0-9]$"
_DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"


class QuarantineEntryRecord(BaseModel):
    """One quarantine entry.

    ``digest`` is the SHA-256 of the redacted-out payload so operators
    can correlate a quarantine row with a specific DLP/DLQ event
    without the row itself carrying the offending bytes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source: Literal["dlp", "dlq", "scanner"]
    tenant: str | None = None
    run_id: str | None = None
    connector: str | None = None
    reason: str
    data_classes: tuple[str, ...] = ()
    digest: str = Field(..., pattern=_DIGEST_PATTERN)
    state: Literal["quarantined", "released", "purged"] = "quarantined"
    released_at: datetime | None = None
    released_by: str | None = None
    purged_at: datetime | None = None
    purged_by: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class QuarantineStore:
    """Async-safe in-process quarantine store.

    Uniqueness is enforced on ``digest`` -- pushing the same digest
    twice returns the existing entry rather than creating a duplicate
    row. That way a chattier DLP client can't inflate the queue.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, QuarantineEntryRecord] = {}
        self._by_digest: dict[str, str] = {}  # digest -> id
        self._lock = Lock()

    async def record(self, entry: QuarantineEntryRecord) -> QuarantineEntryRecord:
        async with self._lock:
            existing_id = self._by_digest.get(entry.digest)
            if existing_id is not None:
                # Return the existing entry so the caller sees the row
                # they would have created (idempotent by digest).
                return self._by_id[existing_id]
            self._by_id[entry.id] = entry
            self._by_digest[entry.digest] = entry.id
            return entry

    async def get(self, entry_id: str) -> QuarantineEntryRecord | None:
        return self._by_id.get(entry_id)

    async def list_filtered(
        self,
        *,
        tenant: str | None,
        source: str | None,
        state: str | None,
        limit: int,
    ) -> list[QuarantineEntryRecord]:
        rows = sorted(
            self._by_id.values(), key=lambda r: r.at, reverse=True  # newest first
        )
        out: list[QuarantineEntryRecord] = []
        for r in rows:
            if tenant is not None and r.tenant != tenant:
                continue
            if source is not None and r.source != source:
                continue
            if state is not None and r.state != state:
                continue
            out.append(r)
            if len(out) >= limit:
                break
        return out

    async def transition(
        self,
        entry_id: str,
        *,
        to_state: Literal["released", "purged"],
        actor: str,
        at: datetime | None = None,
    ) -> QuarantineEntryRecord:
        """Move an entry to a terminal state.

        Raises :class:`KeyError` if the entry is unknown and
        :class:`ValueError` if the transition is illegal (release/purge
        of an already-terminal row).
        """

        async with self._lock:
            existing = self._by_id.get(entry_id)
            if existing is None:
                raise KeyError(entry_id)
            if existing.state != "quarantined":
                raise ValueError(
                    f"entry {entry_id} is {existing.state!r}, cannot "
                    f"transition to {to_state!r}"
                )
            now = at or datetime.now(UTC)
            fields = existing.model_dump()
            fields["state"] = to_state
            if to_state == "released":
                fields["released_at"] = now
                fields["released_by"] = actor
            else:  # purged
                fields["purged_at"] = now
                fields["purged_by"] = actor
            updated = QuarantineEntryRecord(**fields)
            self._by_id[entry_id] = updated
            # We keep ``_by_digest`` pointing at the same id even after
            # purge -- resubmissions of the same digest still dedupe
            # rather than spawning fresh rows.
            return updated


def _get_store(request: Request) -> QuarantineStore:
    store: QuarantineStore | None = getattr(
        request.app.state, "quarantine_store", None
    )
    if store is None:
        store = QuarantineStore()
        request.app.state.quarantine_store = store
    return store


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class QuarantineEntryCreate(BaseModel):
    """Body for ``POST /v1/quarantine``."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["dlp", "dlq", "scanner"]
    tenant: str | None = Field(default=None, pattern=_TENANT_PATTERN)
    run_id: str | None = Field(default=None, max_length=128)
    connector: str | None = Field(default=None, pattern=_CONNECTOR_PATTERN)
    reason: str = Field(..., min_length=1, max_length=1024)
    data_classes: list[str] = Field(default_factory=list)
    digest: str = Field(..., pattern=_DIGEST_PATTERN)
    detail: dict[str, Any] = Field(default_factory=dict)


class QuarantineActionBody(BaseModel):
    """Body for ``POST /v1/quarantine/{id}:release|:purge``.

    ``actor`` is captured on the wire so a caller who is not
    authenticated (Phase D-cross-cutting adds ``require_role``, but
    this router pre-dates that wiring) still leaves a fingerprint.
    """

    model_config = ConfigDict(extra="forbid")

    actor: str = Field(..., min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=1024)


class QuarantineEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    at: datetime
    source: str
    tenant: str | None
    run_id: str | None
    connector: str | None
    reason: str
    data_classes: list[str]
    digest: str
    state: str
    released_at: datetime | None
    released_by: str | None
    purged_at: datetime | None
    purged_by: str | None
    detail: dict[str, Any]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_out(rec: QuarantineEntryRecord) -> QuarantineEntryOut:
    return QuarantineEntryOut(
        id=rec.id,
        at=rec.at,
        source=rec.source,
        tenant=rec.tenant,
        run_id=rec.run_id,
        connector=rec.connector,
        reason=rec.reason,
        data_classes=list(rec.data_classes),
        digest=rec.digest,
        state=rec.state,
        released_at=rec.released_at,
        released_by=rec.released_by,
        purged_at=rec.purged_at,
        purged_by=rec.purged_by,
        detail=dict(rec.detail),
    )


async def _maybe_audit(
    request: Request,
    *,
    actor: str,
    action: str,
    entry_id: str,
    note: str | None,
) -> None:
    """Best-effort audit fan-out.

    The gateway's repository owns the audit log; when it's wired we
    append a row so release/purge decisions are traceable. Failure to
    write audit does NOT roll back the state transition -- that's the
    same tradeoff every other transition in this codebase makes
    (e.g. graduation router).
    """

    repo = getattr(request.app.state, "repository", None)
    if repo is None:
        return
    try:
        from control_plane_api.records import AuditRecord

        await repo.append_audit(
            AuditRecord(
                actor=actor,
                action=action,
                resource_type="quarantine",
                resource_id=entry_id,
                detail={"note": note} if note else {},
            )
        )
    except Exception:  # noqa: BLE001 -- audit fan-out is best-effort
        # A misconfigured repository must not break the mutation.
        return


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=list[QuarantineEntryOut],
    summary="List quarantine entries",
)
async def list_entries(
    request: Request,
    tenant: str | None = None,
    source: str | None = Query(default=None, pattern=r"^(dlp|dlq|scanner)$"),
    state: str | None = Query(
        default=None, pattern=r"^(quarantined|released|purged)$"
    ),
    limit: int = Query(100, ge=1, le=500),
) -> list[QuarantineEntryOut]:
    """List quarantine entries, newest first.

    Defaults to ``limit=100`` and no state filter -- the console
    typically shows ``state=quarantined`` first and then flips filters
    to inspect released/purged history."""

    store = _get_store(request)
    rows = await store.list_filtered(
        tenant=tenant, source=source, state=state, limit=limit
    )
    return [_to_out(r) for r in rows]


@router.post(
    "",
    response_model=QuarantineEntryOut,
    status_code=status.HTTP_201_CREATED,
    responses=BAD_REQUEST,
    summary="Record a quarantine entry (internal push)",
)
async def record_entry(
    body: QuarantineEntryCreate, request: Request
) -> QuarantineEntryOut:
    store = _get_store(request)
    entry = QuarantineEntryRecord(
        source=body.source,
        tenant=body.tenant,
        run_id=body.run_id,
        connector=body.connector,
        reason=body.reason,
        data_classes=tuple(body.data_classes),
        digest=body.digest,
        detail=dict(body.detail),
    )
    saved = await store.record(entry)
    return _to_out(saved)


@router.get(
    "/{entry_id}",
    response_model=QuarantineEntryOut,
    responses=NOT_FOUND,
    summary="Read one quarantine entry",
)
async def get_entry(
    entry_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> QuarantineEntryOut:
    store = _get_store(request)
    rec = await store.get(entry_id)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="quarantine entry not found",
        )
    return _to_out(rec)


@router.post(
    "/{entry_id}:release",
    response_model=QuarantineEntryOut,
    responses=merge(NOT_FOUND, CONFLICT),
    summary="Release a quarantine entry",
)
async def release_entry(
    body: QuarantineActionBody,
    entry_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> QuarantineEntryOut:
    """Transition an entry from ``quarantined`` -> ``released``.

    Idempotency: releasing an already-released entry returns 409 so
    the caller notices instead of silently no-oping.
    """

    store = _get_store(request)
    try:
        updated = await store.transition(
            entry_id, to_state="released", actor=body.actor
        )
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="quarantine entry not found",
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    await _maybe_audit(
        request,
        actor=body.actor,
        action="quarantine.released",
        entry_id=entry_id,
        note=body.note,
    )
    return _to_out(updated)


@router.post(
    "/{entry_id}:purge",
    response_model=QuarantineEntryOut,
    responses=merge(NOT_FOUND, CONFLICT),
    summary="Purge a quarantine entry",
)
async def purge_entry(
    body: QuarantineActionBody,
    entry_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> QuarantineEntryOut:
    """Transition an entry from ``quarantined`` -> ``purged``.

    Unlike ``:release``, the entry row is *not* deleted -- we keep the
    metadata so an auditor can still enumerate purge history. The
    underlying payload was never stored in the first place, so
    "purged" here is really "sealed as un-releasable".
    """

    store = _get_store(request)
    try:
        updated = await store.transition(
            entry_id, to_state="purged", actor=body.actor
        )
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="quarantine entry not found",
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    await _maybe_audit(
        request,
        actor=body.actor,
        action="quarantine.purged",
        entry_id=entry_id,
        note=body.note,
    )
    return _to_out(updated)


__all__: list[str] = [
    "QuarantineEntryRecord",
    "QuarantineStore",
    "router",
]

# Sanity: keep the constant tuples referenced so ruff doesn't dead-code them.
assert _SOURCE and _STATE

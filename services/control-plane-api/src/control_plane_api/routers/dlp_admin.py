"""DLP admin router (Phase C of the web-console API plan).

Web_page.md §6 asks for:

* ``GET /v1/dlp/policies``           -- list DLP profiles.
* ``POST /v1/dlp/policies``          -- create a profile.
* ``GET /v1/dlp/policies/{name}``    -- read one.
* ``PUT /v1/dlp/policies/{name}``    -- upsert one.
* ``DELETE /v1/dlp/policies/{name}`` -- delete one.
* ``GET /v1/dlp/findings?...``       -- browse recorded DLP hits.
* ``POST /v1/dlp/findings``          -- INTERNAL: the DLP service (or
  a wrapper on top of ``POST /v1/scan``) pushes one finding row per
  ``Action.REDACT`` / ``Action.REFUSE`` verdict.

Design
------

1. **Gateway-local stores.** Profiles and findings live in-memory on
   ``app.state`` -- matches the Phase B pattern (durable storage is
   Phase D). The DLP service continues to boot with its own
   shipped profile map; the gateway store is the *console-editable*
   overlay the runtime reads via a Phase D admin call.
2. **Findings are audit-shaped.** Each finding is
   ``{id, at, tenant, action, profile, data_classes, hits_count, run_id?}``.
   No payload is stored -- storing the original text would violate
   the very policy the row is documenting.
3. **Push, not pull.** The DLP service reports findings to the
   gateway via ``POST /v1/dlp/findings`` so the console has a
   single source-of-truth without teaching every scan-caller to
   fan out to two backends. For now that push is optional; when
   the DLP service is silent, the findings view is empty.
4. **The action-scan endpoint stays a proxy.** ``POST /v1/dlp/scan``
   is already forwarded to the DLP service by ``routers/proxy.py``
   (Phase A). This router only owns the admin surface.
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, CONFLICT, NOT_FOUND, merge

router = APIRouter(prefix="/v1/dlp", tags=["dlp-admin"])


# ---------------------------------------------------------------------------
# In-memory profile store
# ---------------------------------------------------------------------------


_ACTION_PATTERN = r"^(allow|redact|refuse)$"
_DATACLASS_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


class DlpProfileRecord(BaseModel):
    """One DLP profile.

    Mirrors :class:`cf_dlp.DlpProfile` but keeps the string form of
    ``DataClass`` on the wire so the console can render a free-form
    editor without importing the Python enum.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str = ""
    actions: dict[str, str] = Field(
        default_factory=dict,
        description="Map of ``DataClass`` -> action (one of ``allow``, ``redact``, ``refuse``).",
    )
    default_action: str = Field(
        default="redact",
        pattern=_ACTION_PATTERN,
        description="Action for hits whose data class isn't in ``actions``.",
    )
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class DlpProfileStore:
    """Async-safe in-process profile store."""

    def __init__(self) -> None:
        self._by_name: dict[str, DlpProfileRecord] = {}
        self._lock = Lock()

    async def list_all(self) -> list[DlpProfileRecord]:
        return sorted(self._by_name.values(), key=lambda r: r.name)

    async def get(self, name: str) -> DlpProfileRecord | None:
        return self._by_name.get(name)

    async def create(self, record: DlpProfileRecord) -> DlpProfileRecord:
        async with self._lock:
            if record.name in self._by_name:
                raise ValueError(f"dlp profile {record.name!r} already exists")
            self._by_name[record.name] = record
            return record

    async def upsert(self, record: DlpProfileRecord) -> DlpProfileRecord:
        async with self._lock:
            self._by_name[record.name] = record
            return record

    async def delete(self, name: str) -> bool:
        async with self._lock:
            return self._by_name.pop(name, None) is not None


def _get_profile_store(request: Request) -> DlpProfileStore:
    store: DlpProfileStore | None = getattr(request.app.state, "dlp_profile_store", None)
    if store is None:
        store = DlpProfileStore()
        request.app.state.dlp_profile_store = store
    return store


# ---------------------------------------------------------------------------
# Findings store
# ---------------------------------------------------------------------------


class DlpFindingRecord(BaseModel):
    """One redact/refuse event recorded by the scan surface."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    tenant: str | None = None
    action: str = Field(..., pattern=_ACTION_PATTERN)
    profile: str
    data_classes: tuple[str, ...] = ()
    hits_count: int = 0
    run_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class DlpFindingStore:
    """Bounded, in-process findings ring.

    The store keeps at most :attr:`max_rows` recent findings so a
    misbehaving scanner cannot balloon gateway memory. Older rows are
    evicted FIFO. This is intentional: the console renders "recent"
    findings; long-term retention belongs in a proper audit sink
    (Phase D).
    """

    def __init__(self, *, max_rows: int = 10_000) -> None:
        self._rows: list[DlpFindingRecord] = []
        self._lock = Lock()
        self._max_rows = max_rows

    async def record(self, finding: DlpFindingRecord) -> DlpFindingRecord:
        async with self._lock:
            self._rows.append(finding)
            if len(self._rows) > self._max_rows:
                # Drop the oldest 10 % in one go so we're not evicting
                # on every subsequent write.
                cutoff = len(self._rows) - int(self._max_rows * 0.9)
                self._rows = self._rows[cutoff:]
            return finding

    async def list_filtered(
        self,
        *,
        tenant: str | None,
        action: str | None,
        profile: str | None,
        since: datetime | None,
        limit: int,
    ) -> list[DlpFindingRecord]:
        rows = list(self._rows)
        rows.reverse()  # newest first
        out: list[DlpFindingRecord] = []
        for r in rows:
            if tenant is not None and r.tenant != tenant:
                continue
            if action is not None and r.action != action:
                continue
            if profile is not None and r.profile != profile:
                continue
            if since is not None and r.at < since:
                continue
            out.append(r)
            if len(out) >= limit:
                break
        return out


def _get_finding_store(request: Request) -> DlpFindingStore:
    store: DlpFindingStore | None = getattr(request.app.state, "dlp_finding_store", None)
    if store is None:
        store = DlpFindingStore()
        request.app.state.dlp_finding_store = store
    return store


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class DlpProfileUpsert(BaseModel):
    """Body for ``POST /v1/dlp/policies`` and ``PUT /v1/dlp/policies/{name}``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    description: str = ""
    actions: dict[str, str] = Field(default_factory=dict)
    default_action: str = Field(default="redact", pattern=_ACTION_PATTERN)


class DlpProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    name: str
    description: str
    actions: dict[str, str]
    default_action: str
    created_at: datetime
    updated_at: datetime


class DlpFindingCreate(BaseModel):
    """Body for the DLP service's ``POST /v1/dlp/findings`` push."""

    model_config = ConfigDict(extra="forbid")

    tenant: str | None = None
    action: str = Field(..., pattern=_ACTION_PATTERN)
    profile: str
    data_classes: list[str] = Field(default_factory=list)
    hits_count: int = Field(default=0, ge=0, le=1_000_000, strict=True)
    run_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class DlpFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    at: datetime
    tenant: str | None
    action: str
    profile: str
    data_classes: list[str]
    hits_count: int
    run_id: str | None
    detail: dict[str, Any]


# ---------------------------------------------------------------------------
# Validation helper
# ---------------------------------------------------------------------------


def _validate_actions(actions: dict[str, str]) -> None:
    """Reject profiles whose per-data-class actions are malformed.

    Pydantic validates the wire shape but not the semantics; we
    enforce here so a bad ``actions`` map surfaces as 400 rather
    than a 500 deep in the resolver.
    """

    import re

    dc_re = re.compile(_DATACLASS_PATTERN)
    action_re = re.compile(_ACTION_PATTERN)
    for k, v in actions.items():
        if not dc_re.match(k):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"invalid data class name {k!r}",
            )
        if not action_re.match(v):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"invalid action {v!r} for data class {k!r}",
            )


# ---------------------------------------------------------------------------
# Profile endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/policies",
    response_model=list[DlpProfileOut],
    summary="List DLP profiles",
)
async def list_profiles(request: Request) -> list[DlpProfileOut]:
    store = _get_profile_store(request)
    return [
        DlpProfileOut(
            name=r.name,
            description=r.description,
            actions=dict(r.actions),
            default_action=r.default_action,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in await store.list_all()
    ]


@router.post(
    "/policies",
    response_model=DlpProfileOut,
    status_code=status.HTTP_201_CREATED,
    responses=merge(BAD_REQUEST, CONFLICT),
    summary="Create a DLP profile",
)
async def create_profile(
    body: DlpProfileUpsert, request: Request
) -> DlpProfileOut:
    _validate_actions(body.actions)
    store = _get_profile_store(request)
    record = DlpProfileRecord(
        name=body.name,
        description=body.description,
        actions=body.actions,
        default_action=body.default_action,
    )
    try:
        saved = await store.create(record)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return DlpProfileOut(
        name=saved.name,
        description=saved.description,
        actions=dict(saved.actions),
        default_action=saved.default_action,
        created_at=saved.created_at,
        updated_at=saved.updated_at,
    )


@router.get(
    "/policies/{name}",
    response_model=DlpProfileOut,
    responses=NOT_FOUND,
    summary="Read one DLP profile",
)
async def get_profile(
    name: str = Path(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$"),
    *,
    request: Request,
) -> DlpProfileOut:
    store = _get_profile_store(request)
    rec = await store.get(name)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="dlp profile not found"
        )
    return DlpProfileOut(
        name=rec.name,
        description=rec.description,
        actions=dict(rec.actions),
        default_action=rec.default_action,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


@router.put(
    "/policies/{name}",
    response_model=DlpProfileOut,
    responses=BAD_REQUEST,
    summary="Upsert a DLP profile",
)
async def upsert_profile(
    body: DlpProfileUpsert,
    name: str = Path(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$"),
    *,
    request: Request,
) -> DlpProfileOut:
    """Replace-or-insert a profile.

    Path name wins over body name to prevent identity mismatch; a
    body carrying a different name is silently ignored (we could
    400 but the natural expectation is "the URL is the id").
    """

    _validate_actions(body.actions)
    store = _get_profile_store(request)
    existing = await store.get(name)
    created_at = existing.created_at if existing else datetime.now(UTC)
    record = DlpProfileRecord(
        name=name,
        description=body.description,
        actions=body.actions,
        default_action=body.default_action,
        created_at=created_at,
        updated_at=datetime.now(UTC),
    )
    saved = await store.upsert(record)
    return DlpProfileOut(
        name=saved.name,
        description=saved.description,
        actions=dict(saved.actions),
        default_action=saved.default_action,
        created_at=saved.created_at,
        updated_at=saved.updated_at,
    )


@router.delete(
    "/policies/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
    summary="Delete a DLP profile",
)
async def delete_profile(
    name: str = Path(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$"),
    *,
    request: Request,
) -> None:
    store = _get_profile_store(request)
    if not await store.delete(name):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="dlp profile not found"
        )


# ---------------------------------------------------------------------------
# Findings endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/findings",
    response_model=list[DlpFindingOut],
    summary="Recent DLP redact/refuse events",
)
async def list_findings(
    request: Request,
    tenant: str | None = None,
    action: str | None = Query(default=None, pattern=_ACTION_PATTERN),
    profile: str | None = None,
    since: datetime | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[DlpFindingOut]:
    store = _get_finding_store(request)
    rows = await store.list_filtered(
        tenant=tenant,
        action=action,
        profile=profile,
        since=since,
        limit=limit,
    )
    return [
        DlpFindingOut(
            id=r.id,
            at=r.at,
            tenant=r.tenant,
            action=r.action,
            profile=r.profile,
            data_classes=list(r.data_classes),
            hits_count=r.hits_count,
            run_id=r.run_id,
            detail=dict(r.detail),
        )
        for r in rows
    ]


@router.post(
    "/findings",
    response_model=DlpFindingOut,
    status_code=status.HTTP_201_CREATED,
    responses=BAD_REQUEST,
    summary="Record a DLP finding (internal push from the DLP service)",
)
async def record_finding(
    body: DlpFindingCreate, request: Request
) -> DlpFindingOut:
    """Append one finding to the gateway's ring.

    Called by the DLP service after every ``REDACT``/``REFUSE``
    verdict. ``allow`` verdicts are accepted (for shadow-mode
    profiles) but the console filters them out by default -- the
    endpoint doesn't drop them so operators can debug false negatives.
    """

    store = _get_finding_store(request)
    saved = await store.record(
        DlpFindingRecord(
            tenant=body.tenant,
            action=body.action,
            profile=body.profile,
            data_classes=tuple(body.data_classes),
            hits_count=body.hits_count,
            run_id=body.run_id,
            detail=dict(body.detail),
        )
    )
    return DlpFindingOut(
        id=saved.id,
        at=saved.at,
        tenant=saved.tenant,
        action=saved.action,
        profile=saved.profile,
        data_classes=list(saved.data_classes),
        hits_count=saved.hits_count,
        run_id=saved.run_id,
        detail=dict(saved.detail),
    )


__all__ = [
    "DlpFindingCreate",
    "DlpFindingOut",
    "DlpFindingRecord",
    "DlpFindingStore",
    "DlpProfileOut",
    "DlpProfileRecord",
    "DlpProfileStore",
    "DlpProfileUpsert",
    "router",
]
"""Residency rules router (Phase D of the web-console API plan).

Web_page.md §6 / plan §5 ask for:

* ``GET  /v1/residency/rules``           -- list configured rules.
* ``POST /v1/residency/rules``           -- create a rule.
* ``GET  /v1/residency/rules/{id}``      -- read one.
* ``PUT  /v1/residency/rules/{id}``      -- upsert one.
* ``DELETE /v1/residency/rules/{id}``    -- delete one.

Design
------
Residency rules today live only in ``ConnectorPackage.residency`` on the
package manifest (declarative, baked at publish). Phase D adds a
runtime *override* store the scheduler can consult before dispatch --
so ops can pin an already-published package to a narrower region set
without republishing.

A rule is:

    ResidencyRule = {
        id, tenant, package?, capability?, allowed_regions[], deny_reason?,
        active, created_at, updated_at
    }

Matching is most-specific-first:
    (tenant, package, capability) > (tenant, package) > (tenant,)

The scheduler pulls rules via a Phase D dispatch hook (out of scope for
this router) and applies them as an intersection with the package's
declared residency. This router owns only the console-editable
overlay.

Storage is in-memory on ``app.state.residency_store`` -- same pattern
as ``dlp_profile_store`` / ``settings_store``. A durable
``residency_rule`` table is Phase D-durable and lives one PR away.
"""

from __future__ import annotations

import uuid
from asyncio import Lock
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Path, Request, status
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.http_errors import BAD_REQUEST, CONFLICT, NOT_FOUND, merge

router = APIRouter(prefix="/v1/residency", tags=["residency"])


# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


_REGION_PATTERN = r"^[a-z]{2}(-[a-z0-9]+){1,3}$"
"""Cloud-region shape: ``us-east-1``, ``eu-west-2``, ``ap-south-1``.

Kept loose on purpose -- residency policy targets abstract regions
(``eu``) as well as concrete AWS/GCP names. The scheduler does the
final match against its own pool set."""

_TENANT_PATTERN = r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$"
_PACKAGE_PATTERN = r"^[a-z][a-z0-9_\-]{0,126}[a-z0-9]$"
_CAPABILITY_PATTERN = r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$"


class ResidencyRuleRecord(BaseModel):
    """One residency-override rule.

    ``tenant`` is required (rules are always scoped to a tenant);
    ``package``/``capability`` narrow the match. ``allowed_regions``
    is the set intersected with the package's declared residency at
    dispatch. Empty ``allowed_regions`` means "deny all" and forces
    the scheduler to reject dispatch with ``deny_reason``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tenant: str = Field(..., pattern=_TENANT_PATTERN)
    package: str | None = Field(default=None, pattern=_PACKAGE_PATTERN)
    capability: str | None = Field(default=None, pattern=_CAPABILITY_PATTERN)
    allowed_regions: tuple[str, ...] = Field(default=())
    deny_reason: str | None = None
    active: bool = True
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ResidencyRuleStore:
    """Async-safe in-process residency-rule store.

    Uniqueness is enforced on the tuple ``(tenant, package, capability)``
    -- two rules with the exact same scope are ambiguous, so
    :meth:`create` rejects duplicates with ``ValueError``. ``upsert``
    replaces by ``id``.
    """

    def __init__(self) -> None:
        self._by_id: dict[str, ResidencyRuleRecord] = {}
        self._lock = Lock()

    @staticmethod
    def _scope(rec: ResidencyRuleRecord) -> tuple[str, str | None, str | None]:
        return (rec.tenant, rec.package, rec.capability)

    async def list_all(self) -> list[ResidencyRuleRecord]:
        # Deterministic order: most-specific first, then by created_at.
        # (Callers filter/paginate over this.)
        def key(r: ResidencyRuleRecord) -> tuple[int, str, str]:
            specificity = (
                (0 if r.capability else 1),
                (0 if r.package else 1),
            )
            return (
                specificity[0] + specificity[1],
                r.tenant,
                r.id,
            )

        return sorted(self._by_id.values(), key=key)

    async def get(self, rule_id: str) -> ResidencyRuleRecord | None:
        return self._by_id.get(rule_id)

    async def create(self, record: ResidencyRuleRecord) -> ResidencyRuleRecord:
        async with self._lock:
            scope = self._scope(record)
            for existing in self._by_id.values():
                if self._scope(existing) == scope:
                    raise ValueError(
                        f"residency rule for scope {scope!r} already exists "
                        f"(id={existing.id})"
                    )
            self._by_id[record.id] = record
            return record

    async def upsert(self, record: ResidencyRuleRecord) -> ResidencyRuleRecord:
        async with self._lock:
            self._by_id[record.id] = record
            return record

    async def delete(self, rule_id: str) -> bool:
        async with self._lock:
            return self._by_id.pop(rule_id, None) is not None


def _get_store(request: Request) -> ResidencyRuleStore:
    store: ResidencyRuleStore | None = getattr(
        request.app.state, "residency_store", None
    )
    if store is None:
        store = ResidencyRuleStore()
        request.app.state.residency_store = store
    return store


# ---------------------------------------------------------------------------
# Wire DTOs
# ---------------------------------------------------------------------------


class ResidencyRuleUpsert(BaseModel):
    """Body for ``POST /v1/residency/rules`` and ``PUT /v1/residency/rules/{id}``."""

    model_config = ConfigDict(extra="forbid")

    tenant: str = Field(..., pattern=_TENANT_PATTERN)
    package: str | None = Field(default=None, pattern=_PACKAGE_PATTERN)
    capability: str | None = Field(default=None, pattern=_CAPABILITY_PATTERN)
    allowed_regions: list[str] = Field(default_factory=list)
    deny_reason: str | None = Field(default=None, max_length=512)
    active: bool = Field(default=True, strict=True)


class ResidencyRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    tenant: str
    package: str | None
    capability: str | None
    allowed_regions: list[str]
    deny_reason: str | None
    active: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_regions(regions: list[str]) -> None:
    """Reject malformed region names before they enter the store.

    Pydantic can't apply ``pattern=`` inside a ``list[str]`` field, so
    we validate element-wise here rather than 500ing at scheduler
    dispatch time.
    """

    import re

    rx = re.compile(_REGION_PATTERN)
    seen: set[str] = set()
    for r in regions:
        if not rx.match(r):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"invalid region name {r!r}",
            )
        if r in seen:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"duplicate region {r!r}",
            )
        seen.add(r)


def _validate_scope(package: str | None, capability: str | None) -> None:
    """Capability without package is meaningless -- reject it.

    A rule scoped to ``(tenant=None, package=None, capability=X)``
    would match nothing at dispatch, so we surface that as 400
    instead of silently accepting a dead rule.
    """

    if capability is not None and package is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="capability requires package (a capability rule without a package matches nothing)",
        )


def _to_out(rec: ResidencyRuleRecord) -> ResidencyRuleOut:
    return ResidencyRuleOut(
        id=rec.id,
        tenant=rec.tenant,
        package=rec.package,
        capability=rec.capability,
        allowed_regions=list(rec.allowed_regions),
        deny_reason=rec.deny_reason,
        active=rec.active,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/rules",
    response_model=list[ResidencyRuleOut],
    summary="List residency rules",
)
async def list_rules(request: Request) -> list[ResidencyRuleOut]:
    store = _get_store(request)
    return [_to_out(r) for r in await store.list_all()]


@router.post(
    "/rules",
    response_model=ResidencyRuleOut,
    status_code=status.HTTP_201_CREATED,
    responses=merge(BAD_REQUEST, CONFLICT),
    summary="Create a residency rule",
)
async def create_rule(
    body: ResidencyRuleUpsert, request: Request
) -> ResidencyRuleOut:
    _validate_scope(body.package, body.capability)
    _validate_regions(body.allowed_regions)
    store = _get_store(request)
    rec = ResidencyRuleRecord(
        tenant=body.tenant,
        package=body.package,
        capability=body.capability,
        allowed_regions=tuple(body.allowed_regions),
        deny_reason=body.deny_reason,
        active=body.active,
    )
    try:
        saved = await store.create(rec)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    return _to_out(saved)


@router.get(
    "/rules/{rule_id}",
    response_model=ResidencyRuleOut,
    responses=NOT_FOUND,
    summary="Read one residency rule",
)
async def get_rule(
    rule_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> ResidencyRuleOut:
    store = _get_store(request)
    rec = await store.get(rule_id)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="residency rule not found"
        )
    return _to_out(rec)


@router.put(
    "/rules/{rule_id}",
    response_model=ResidencyRuleOut,
    responses=merge(BAD_REQUEST, NOT_FOUND),
    summary="Upsert a residency rule",
)
async def upsert_rule(
    body: ResidencyRuleUpsert,
    rule_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> ResidencyRuleOut:
    """Replace an existing rule (identified by URL id).

    We do NOT allow PUT to create a new id -- that path would let the
    caller pick server-side ids, which fights the ``id: uuid.uuid4()``
    generation policy. A missing id returns 404; use POST to create.
    """

    _validate_scope(body.package, body.capability)
    _validate_regions(body.allowed_regions)
    store = _get_store(request)
    existing = await store.get(rule_id)
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="residency rule not found"
        )
    updated = ResidencyRuleRecord(
        id=rule_id,
        tenant=body.tenant,
        package=body.package,
        capability=body.capability,
        allowed_regions=tuple(body.allowed_regions),
        deny_reason=body.deny_reason,
        active=body.active,
        created_at=existing.created_at,
        updated_at=datetime.now(UTC),
    )
    saved = await store.upsert(updated)
    return _to_out(saved)


@router.delete(
    "/rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
    summary="Delete a residency rule",
)
async def delete_rule(
    rule_id: str = Path(..., min_length=1, max_length=64),
    *,
    request: Request,
) -> None:
    store = _get_store(request)
    if not await store.delete(rule_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="residency rule not found"
        )
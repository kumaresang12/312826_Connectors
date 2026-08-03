"""Waves aggregate view (Phase B of the web-console API plan).

The web console shows a *waves* page that summarises every graduation
proposal + its ring roster in one place. The underlying data lives in
two stores:

- :class:`control_plane_api.graduation.GraduationStore` — one row per
  ``(package, capability, version, target_wave)`` proposal with its
  current state and reviewer.
- :class:`control_plane_api.rings.RingRoster` — one row per
  ``(tenant, package, capability, wave)`` pinning a tenant to a rollout
  ring for that wave.

This router joins the two: for each graduation record, we count the
tenants currently pinned to that ``(package, capability, target_wave)``
so the console can render fan-out without a second round-trip.

Design notes
------------

1. **Read-only.** Mutation still happens on ``/v1/graduation/*`` and on
   the console-friendly aliases ``/v1/waves/{id}:graduate`` /
   ``:reject`` (see :mod:`routers.aliases`). This router only reads.
2. **No new store.** We reuse the shipped :class:`GraduationStore` and
   :class:`RingRoster` app-state objects — no extra migration.
3. **Filter by package** so a package landing page (Web_page.md) can
   ask for just its own waves.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Request, status

from control_plane_api.deps import GraduationStoreDep
from control_plane_api.http_errors import NOT_FOUND, merge
from control_plane_api.schemas import WaveSummary

router = APIRouter(prefix="/v1/waves", tags=["waves"])


def _get_ring_roster(request: Request) -> Any:
    """Return the app-scoped ring roster.

    Kept typed as ``Any`` for parity with :func:`deps.get_quota_registry`
    — the roster protocol lives in :mod:`control_plane_api.rings` but
    the router only needs its ``list_for`` method.
    """

    return getattr(request.app.state, "ring_roster", None)


@router.get(
    "",
    response_model=list[WaveSummary],
    summary="List waves (graduation records + ring fan-out counts)",
)
async def list_waves(
    store: GraduationStoreDep,
    request: Request,
    package: str | None = None,
    capability: str | None = None,
) -> list[WaveSummary]:
    """Aggregate view over :class:`GraduationStore` + :class:`RingRoster`.

    Filtering is optional; without filters we return every known
    graduation record (typically a bounded set — one per proposal).
    """

    # ``GraduationStore.list_for`` requires a package; without one we
    # walk every known package by pulling the roster's assignments and
    # unioning the package set. This is O(assignments) but bounded by
    # the number of graduations the platform has ever seen.
    roster = _get_ring_roster(request)
    records: list[Any] = []

    if package is not None:
        records = await store.list_for(package, capability)
    else:
        # No package filter: derive the package set from the roster if
        # available, else fall back to an empty result rather than
        # walking the entire graduation store (which has no public
        # "list all" method — that would be a store API change).
        if roster is None:
            return []
        # ``list_for`` on the roster requires (package, capability);
        # collect the union of packages from the graduation
        # store's known records via a broad enumeration if the store
        # exposes one. The InMemoryGraduationStore keeps records in
        # ``_by_id``; we access it defensively for read-only use.
        internal = getattr(store, "_by_id", None)
        if not isinstance(internal, dict):
            return []
        seen: set[tuple[str, str]] = set()
        for rec in internal.values():
            seen.add((rec.package, rec.capability))
        for pkg, cap in seen:
            records.extend(await store.list_for(pkg, cap))

    # Decorate each graduation record with its tenant-count.
    out: list[WaveSummary] = []
    for rec in records:
        tenant_count = 0
        if roster is not None:
            assignments = await roster.list_for(rec.package, rec.capability)
            tenant_count = sum(
                1 for a in assignments if a.wave.value == rec.target_wave.value
            )
        out.append(
            WaveSummary(
                id=rec.id,
                package=rec.package,
                capability=rec.capability,
                version=rec.version,
                target_wave=rec.target_wave.value,
                state=rec.state.value,
                scorecard_hash=rec.scorecard_hash,
                reviewer=rec.reviewer,
                ring=rec.ring.value if rec.ring is not None else None,
                reasons=list(rec.reasons),
                proposed_at=rec.proposed_at,
                decided_at=rec.decided_at,
                tenant_count=tenant_count,
            )
        )
    # Newest proposal first so the console shows recent activity on top.
    out.sort(key=lambda w: w.proposed_at, reverse=True)
    return out


@router.get(
    "/{graduation_id}",
    response_model=WaveSummary,
    responses=merge(NOT_FOUND),
    summary="Get one wave (graduation record + tenant fan-out)",
)
async def get_wave(
    # Constrain the id so the colon-suffix custom methods
    # (``/v1/waves/{id}:graduate``, ``:reject``) don't accidentally
    # get matched here by a stray GET probe. FastAPI does not have a
    # built-in "no colon" path-converter, so we do it in a regex on
    # the path param.
    graduation_id: Annotated[str, Path(pattern=r"^[A-Za-z0-9_\-]+$")],
    store: GraduationStoreDep,
    request: Request,
) -> WaveSummary:
    rec = await store.get(graduation_id)
    if rec is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="graduation not found"
        )
    roster = _get_ring_roster(request)
    tenant_count = 0
    if roster is not None:
        assignments = await roster.list_for(rec.package, rec.capability)
        tenant_count = sum(
            1 for a in assignments if a.wave.value == rec.target_wave.value
        )
    return WaveSummary(
        id=rec.id,
        package=rec.package,
        capability=rec.capability,
        version=rec.version,
        target_wave=rec.target_wave.value,
        state=rec.state.value,
        scorecard_hash=rec.scorecard_hash,
        reviewer=rec.reviewer,
        ring=rec.ring.value if rec.ring is not None else None,
        reasons=list(rec.reasons),
        proposed_at=rec.proposed_at,
        decided_at=rec.decided_at,
        tenant_count=tenant_count,
    )


__all__ = ["router"]
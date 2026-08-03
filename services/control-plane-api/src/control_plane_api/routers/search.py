"""Cross-index search (Phase C of the web-console API plan).

Web_page.md §1 asks for ``GET /v1/search?q=<term>`` -- one query,
matches across every top-level resource the console navigates. This
router fans out to the repository (tenants, packages,
connector-instances, secret-refs) and returns a heterogeneous list
where each row carries its ``kind``.

Design
------

1. **Read-only, best-effort.** Search is a discovery aid, not a
   listing API. Missing methods on the repo (e.g. no
   ``list_connector_instances`` when tenant scope isn't given) are
   caught and treated as empty -- the search still succeeds.
2. **Substring on canonical fields.** No tokenisation, no ranking:
   we look for ``q`` (case-insensitive) in each resource's id and
   display fields. The result surface is small enough (thousands of
   rows, not millions) that a full scan is faster than a search
   index right now.
3. **Bounded response.** ``limit`` defaults to 20, capped at 100, so
   the console page never receives an unbounded payload.
4. **Kinds are stable strings.** ``tenant``, ``package``,
   ``connector``, ``secret_ref``. New kinds append; renames are
   forbidden (they'd break the console router).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from control_plane_api.authz import is_platform_admin, resolve_scope_tenant
from control_plane_api.deps import RepoDep, get_principal

router = APIRouter(prefix="/v1/search", tags=["search"])


# ---------------------------------------------------------------------------
# Wire DTO
# ---------------------------------------------------------------------------


class SearchHit(BaseModel):
    """One row of the mixed search result."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(..., description="One of ``tenant``, ``package``, ``connector``, ``secret_ref``.")
    id: str
    label: str = Field(default="", description="Human-friendly display value the console shows in the list.")
    href: str = Field(
        default="",
        description="Console-relative URL the SPA jumps to when the row is selected.",
    )
    detail: dict[str, Any] = Field(
        default_factory=dict,
        description="Kind-specific extras (e.g. package version, connector state).",
    )


class SearchResponse(BaseModel):
    items: list[SearchHit] = Field(default_factory=list)
    truncated: bool = Field(
        default=False,
        description="True when more matches exist than ``limit`` returned.",
    )


# ---------------------------------------------------------------------------
# Matcher
# ---------------------------------------------------------------------------


def _matches(q: str, *fields: str | None) -> bool:
    """Return True if the lowercased ``q`` is a substring of any field.

    ``None`` fields are skipped so a missing display-name doesn't
    tank a match on the id.
    """

    needle = q.lower()
    for f in fields:
        if f is not None and needle in f.lower():
            return True
    return False


# ---------------------------------------------------------------------------
# Fan-out helpers (each swallows AttributeError so a repository that
# doesn't implement a shape simply contributes zero hits).
# ---------------------------------------------------------------------------


async def _search_tenants(
    repo: Any, q: str, *, scope: str | None
) -> list[SearchHit]:
    try:
        rows = await repo.list_tenants()
    except AttributeError:  # pragma: no cover - defensive
        return []
    # Non-admins (scope set) may only see their own tenant in results.
    if scope is not None:
        rows = [r for r in rows if r.id == scope]
    hits: list[SearchHit] = []
    for r in rows:
        if _matches(q, r.id, r.display_name):
            hits.append(
                SearchHit(
                    kind="tenant",
                    id=r.id,
                    label=r.display_name or r.id,
                    href=f"/tenants/{r.id}",
                    detail={"display_name": r.display_name},
                )
            )
    return hits


async def _search_packages(repo: Any, q: str) -> list[SearchHit]:
    try:
        rows = await repo.list_packages()
    except AttributeError:  # pragma: no cover
        return []
    hits: list[SearchHit] = []
    for r in rows:
        if _matches(q, r.name, r.display_name, r.vendor):
            hits.append(
                SearchHit(
                    kind="package",
                    id=r.name,
                    label=r.display_name or r.name,
                    href=f"/connector-types/{r.name}",
                    detail={"vendor": r.vendor},
                )
            )
    return hits


async def _search_connectors(
    repo: Any, q: str, *, scope: str | None
) -> list[SearchHit]:
    """Search connector instances, scoped to the caller's tenant.

    The repository's ``list_connector_instances`` accepts
    ``tenant_id=None`` for a cross-tenant scan (platform admins) and a
    concrete tenant to confine a single-tenant caller.
    """

    try:
        instances = await repo.list_connector_instances(tenant_id=scope)
    except AttributeError:  # pragma: no cover
        return []
    hits: list[SearchHit] = []
    for inst in instances:
        if _matches(q, inst.id, inst.name, inst.display_name, inst.package_name):
            hits.append(
                SearchHit(
                    kind="connector",
                    id=inst.id,
                    label=inst.display_name or inst.name,
                    href=f"/connectors/{inst.id}",
                    detail={
                        "tenant_id": inst.tenant_id,
                        "package_name": inst.package_name,
                        "package_version": inst.package_version,
                        "state": inst.state,
                    },
                )
            )
    return hits


async def _search_secret_refs(
    repo: Any, q: str, *, scope: str | None
) -> list[SearchHit]:
    try:
        rows = await repo.list_secret_refs(tenant_id=scope)
    except AttributeError:  # pragma: no cover
        return []
    hits: list[SearchHit] = []
    for r in rows:
        # Deliberately do NOT match on ``r.uri`` -- the URI may embed a
        # lease id or a path fragment we don't want surfaced by a
        # loose search. Aliases are the intended index.
        if _matches(q, r.id, r.alias):
            hits.append(
                SearchHit(
                    kind="secret_ref",
                    id=r.id,
                    label=r.alias,
                    href=f"/secret-refs/{r.id}",
                    detail={"tenant_id": r.tenant_id},
                )
            )
    return hits


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=SearchResponse,
    summary="Cross-index quick search for the console",
)
async def search(
    repo: RepoDep,
    request: Request,
    q: str = Query(..., min_length=1, max_length=256),
    kind: str | None = Query(
        default=None,
        pattern=r"^(tenant|package|connector|secret_ref)$",
        description="Restrict results to one kind.",
    ),
    limit: int = Query(20, ge=1, le=100),
) -> SearchResponse:
    """Substring search across the shipped resource surface.

    ``kind`` narrows the fan-out to a single index (useful when the
    console page already knows what type it wants). Otherwise we
    query every index and interleave the results in a stable
    kind-then-label order.

    Tenant-scoped resources (tenants, connectors, secret refs) are
    confined to the caller's own tenant unless they are a platform
    admin; the package catalogue is shared and always searchable.
    """

    principal = get_principal(request)
    # ``None`` for admins (cross-tenant scan), else the caller's tenant.
    scope = None if is_platform_admin(principal) else resolve_scope_tenant(
        principal, None
    )

    all_hits: list[SearchHit] = []

    async def _run(k: str) -> None:
        if kind is not None and kind != k:
            return
        if k == "tenant":
            all_hits.extend(await _search_tenants(repo, q, scope=scope))
        elif k == "package":
            all_hits.extend(await _search_packages(repo, q))
        elif k == "connector":
            all_hits.extend(await _search_connectors(repo, q, scope=scope))
        elif k == "secret_ref":
            all_hits.extend(await _search_secret_refs(repo, q, scope=scope))

    for k in ("tenant", "package", "connector", "secret_ref"):
        await _run(k)

    # Stable ordering so the console can diff pages without shuffle.
    all_hits.sort(key=lambda h: (h.kind, h.label.lower(), h.id))
    truncated = len(all_hits) > limit
    return SearchResponse(items=all_hits[:limit], truncated=truncated)


__all__ = ["SearchHit", "SearchResponse", "router"]
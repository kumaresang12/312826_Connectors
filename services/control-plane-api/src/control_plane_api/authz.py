"""Phase 2 authorization: tenant scoping + RBAC enforcement.

Two concerns live here, both building on the verified principal that the
Phase 1 auth middleware stashes on ``request.state`` (see
``control_plane_api.auth``):

1. **Tenant scoping.** :func:`resolve_scope_tenant` turns an optional
   ``?tenant_id=`` query param into the *effective* tenant for a request.
   A platform admin may scope to any tenant (or all); everyone else is
   pinned to their own ``principal.tenant``. :data:`ScopedTenantDep`
   wires this as a drop-in replacement for the old
   ``tenant_id: str | None = None`` list-endpoint parameter.

2. **RBAC.** :func:`require_permission` is a dependency factory used on
   mutating routes; it loads the caller's role bindings for their tenant,
   unions the granted permission strings, and enforces the required one.

Both are **no-ops in dev mode** (``auth_mode="dev"``): every caller is
treated as a platform admin so the existing test-suite and the local
console keep working unchanged. Enforcement only bites in
``keycloak`` mode. See docs/architecture/auth_pcid_like_flow.md §10.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from cf_auth import VerifiedPrincipal
from fastapi import Depends, HTTPException, Query, Request, status

from control_plane_api.deps import RepoDep, get_principal
from control_plane_api.records import RoleRecord
from control_plane_api.repository import DuplicateError
from control_plane_api.settings import get_settings

# A Keycloak-minted scope that marks a caller as a platform operator
# (cross-tenant admin). Orthogonal to RBAC role bindings.
PLATFORM_ADMIN_SCOPE = "platform:admin"


# ---------------------------------------------------------------------------
# Default roles (seeded in keycloak mode)
# ---------------------------------------------------------------------------

# Permission grammar: ``<resource>:<action>``. ``*`` grants everything;
# ``<resource>:*`` grants every action on a resource. Mirrors the role
# set documented in docs/architecture/security-model.md.
DEFAULT_ROLES: dict[str, tuple[str, list[str]]] = {
    "platform-admin": ("Full platform control, including tenant creation.", ["*"]),
    "tenant-admin": (
        "Full control within one tenant.",
        ["connectors:*", "secrets:*", "pats:*", "runs:*", "rbac:*"],
    ),
    "tenant-operator": (
        "Invoke capabilities and view runs; no config changes.",
        ["connectors:read", "connectors:execute", "runs:*", "secrets:read"],
    ),
    "tenant-auditor": (
        "Read-only, including the audit log.",
        [
            "connectors:read",
            "runs:read",
            "secrets:read",
            "pats:read",
            "audit:read",
        ],
    ),
}


def _dev_mode() -> bool:
    return get_settings().auth_mode == "dev"


def is_platform_admin(principal: VerifiedPrincipal | None) -> bool:
    """Return True if the caller may act across tenants.

    Dev mode treats everyone as an admin (permissive). In keycloak mode
    the caller must carry the :data:`PLATFORM_ADMIN_SCOPE`.
    """

    if _dev_mode():
        return True
    if principal is None:
        return False
    return PLATFORM_ADMIN_SCOPE in principal.scopes


def resolve_scope_tenant(
    principal: VerifiedPrincipal | None, tenant_id_override: str | None
) -> str | None:
    """Return the effective tenant a request may read.

    - Platform admin: ``tenant_id_override`` verbatim (``None`` => all
      tenants).
    - Otherwise: forced to ``principal.tenant``; an override naming a
      different tenant is a 403 (no cross-tenant read).
    """

    if is_platform_admin(principal):
        return tenant_id_override
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail="authentication required"
        )
    if tenant_id_override is not None and tenant_id_override != principal.tenant:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="cross-tenant access denied"
        )
    return principal.tenant


def scoped_tenant(
    request: Request, tenant_id: str | None = Query(default=None)
) -> str | None:
    """FastAPI dependency: the effective tenant for a list endpoint.

    Keeps the public ``?tenant_id=`` query param (so the OpenAPI schema
    is unchanged) but returns the *scoped* value the handler should pass
    to the repository.
    """

    return resolve_scope_tenant(get_principal(request), tenant_id)


ScopedTenantDep = Annotated[str | None, Depends(scoped_tenant)]


def require_tenant_match(
    principal: VerifiedPrincipal | None, tenant_id: str
) -> None:
    """Assert a create/write targets the caller's own tenant.

    Platform admins may write into any tenant; everyone else is confined
    to ``principal.tenant``.
    """

    if is_platform_admin(principal):
        return
    if principal is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail="authentication required"
        )
    if tenant_id != principal.tenant:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=f"cannot write into tenant {tenant_id!r}",
        )


def _permitted(granted: set[str], required: str) -> bool:
    if "*" in granted or required in granted:
        return True
    resource = required.split(":", 1)[0]
    return f"{resource}:*" in granted


def require_permission(
    permission: str,
) -> Callable[[Request, RepoDep], Awaitable[None]]:
    """Build a dependency that enforces ``permission`` via RBAC.

    Platform admins (and every caller in dev mode) pass unconditionally.
    Otherwise the caller's role bindings for their tenant are loaded, the
    granted permission strings unioned, and the required one checked.
    """

    async def _dep(request: Request, repo: RepoDep) -> None:
        principal = get_principal(request)
        if is_platform_admin(principal):
            return
        if principal is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, detail="authentication required"
            )
        bindings = await repo.list_bindings_for_principal(
            principal.tenant, principal.subject
        )
        granted: set[str] = set()
        for binding in bindings:
            role = await repo.get_role(binding.role_id)
            if role is not None:
                granted.update(role.permissions)
        if not _permitted(granted, permission):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                detail=f"missing permission {permission!r}",
            )

    return _dep


async def seed_default_roles(repo: object) -> None:
    """Idempotently create the default role set (keycloak mode only).

    Skipped in dev mode: dev callers are admins and RBAC is a no-op, so
    seeding would only perturb the in-memory repo the tests share.
    """

    if _dev_mode():
        return
    create_role = getattr(repo, "create_role", None)
    get_role = getattr(repo, "get_role", None)
    if create_role is None or get_role is None:  # pragma: no cover - defensive
        return
    for role_id, (description, permissions) in DEFAULT_ROLES.items():
        if await get_role(role_id) is not None:
            continue
        try:
            await create_role(
                RoleRecord(
                    id=role_id, description=description, permissions=list(permissions)
                )
            )
        except DuplicateError:  # pragma: no cover - race on concurrent boot
            continue


__all__ = [
    "DEFAULT_ROLES",
    "PLATFORM_ADMIN_SCOPE",
    "ScopedTenantDep",
    "is_platform_admin",
    "require_permission",
    "require_tenant_match",
    "resolve_scope_tenant",
    "scoped_tenant",
    "seed_default_roles",
]

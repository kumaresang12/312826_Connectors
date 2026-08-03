"""Bundle store abstraction and in-memory implementation."""

from __future__ import annotations

from typing import Protocol

from cf_policy.models import PolicyBundle


class BundleStore(Protocol):
    """Persistence surface for policy bundles.

    All methods are async so real backends (Postgres, S3, git) can slot
    in without changing callers.
    """

    async def put(self, bundle: PolicyBundle) -> None: ...
    async def get(self, bundle_id: str) -> PolicyBundle | None: ...
    async def delete(self, bundle_id: str) -> bool: ...
    async def list(
        self,
        *,
        tenant_id: str | None = None,
        include_global: bool = True,
    ) -> list[PolicyBundle]: ...


class InMemoryBundleStore:
    """Process-local store used by tests and offline dev."""

    def __init__(self) -> None:
        self._bundles: dict[str, PolicyBundle] = {}

    async def put(self, bundle: PolicyBundle) -> None:
        self._bundles[bundle.id] = bundle

    async def get(self, bundle_id: str) -> PolicyBundle | None:
        return self._bundles.get(bundle_id)

    async def delete(self, bundle_id: str) -> bool:
        return self._bundles.pop(bundle_id, None) is not None

    async def list(
        self,
        *,
        tenant_id: str | None = None,
        include_global: bool = True,
    ) -> list[PolicyBundle]:
        out: list[PolicyBundle] = []
        for b in self._bundles.values():
            if tenant_id is None:
                out.append(b)
                continue
            if b.tenant_id == tenant_id:
                out.append(b)
            elif include_global and b.tenant_id is None:
                out.append(b)
        # Deterministic order for API responses / tests.
        return sorted(out, key=lambda b: b.id)

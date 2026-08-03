"""Per-tenant / per-connector quota registry.

The scheduler consults this before enforcing token-bucket backpressure
so a control-plane operator can raise or lower a specific tenant's rate
without redeploying the scheduler. The registry is a small key-value
store keyed by ``(tenant, connector)``, with ``connector=None`` acting
as the tenant-wide default; falling back to the scheduler-wide defaults
when no entry exists.

The API is deliberately narrow:

* ``get(tenant, connector)``   - return the effective ``TenantQuota``.
* ``set(tenant, connector, quota)`` - upsert (control-plane API).
* ``list_for_tenant(tenant)``  - snapshot for GET /v1/tenants/{id}/quota.
* ``delete(tenant, connector)`` - drop back to defaults.

An in-memory implementation ships here for tests and single-process
runs. Multi-node deployments back the same Protocol with Redis or the
control-plane's Postgres store (deferred; slot open on the Protocol).
"""

from __future__ import annotations

import asyncio
from typing import Protocol, runtime_checkable

from cf_core._base import CFModel
from pydantic import Field


class TenantQuota(CFModel):
    """Immutable value object describing a bucket configuration.

    ``capacity``    - burst size (tokens).
    ``refill_rate`` - tokens added per second when below capacity.
    """

    capacity: float = Field(..., gt=0.0)
    refill_rate: float = Field(..., gt=0.0)


@runtime_checkable
class QuotaRegistry(Protocol):
    """Reads + writes ``TenantQuota`` overrides.

    Implementations must be safe to call from multiple asyncio tasks.
    Missing entries return ``None`` from ``get`` so the caller applies
    scheduler-wide defaults.
    """

    async def get(
        self, tenant: str, connector: str | None = None
    ) -> TenantQuota | None:  # pragma: no cover - protocol
        ...

    async def set(
        self,
        tenant: str,
        connector: str | None,
        quota: TenantQuota,
    ) -> None:  # pragma: no cover - protocol
        ...

    async def delete(
        self, tenant: str, connector: str | None = None
    ) -> bool:  # pragma: no cover - protocol
        ...

    async def list_for_tenant(
        self, tenant: str
    ) -> dict[str | None, TenantQuota]:  # pragma: no cover - protocol
        ...


class InMemoryQuotaRegistry:
    """Process-local ``QuotaRegistry``.

    Suitable for the single-process test harness where the control-plane
    API and the scheduler share the same instance. Multi-node deployments
    should wire a Redis/DB implementation.

    Storage shape: ``{tenant: {connector_or_None: TenantQuota}}``.
    """

    __slots__ = ("_data", "_lock")

    def __init__(self) -> None:
        self._data: dict[str, dict[str | None, TenantQuota]] = {}
        self._lock = asyncio.Lock()

    async def get(
        self, tenant: str, connector: str | None = None
    ) -> TenantQuota | None:
        async with self._lock:
            per_tenant = self._data.get(tenant)
            if per_tenant is None:
                return None
            # Prefer per-connector; fall back to tenant-wide default.
            if connector is not None and connector in per_tenant:
                return per_tenant[connector]
            return per_tenant.get(None)

    async def set(
        self,
        tenant: str,
        connector: str | None,
        quota: TenantQuota,
    ) -> None:
        async with self._lock:
            self._data.setdefault(tenant, {})[connector] = quota

    async def delete(
        self, tenant: str, connector: str | None = None
    ) -> bool:
        async with self._lock:
            per_tenant = self._data.get(tenant)
            if per_tenant is None or connector not in per_tenant:
                return False
            del per_tenant[connector]
            if not per_tenant:
                del self._data[tenant]
            return True

    async def list_for_tenant(
        self, tenant: str
    ) -> dict[str | None, TenantQuota]:
        async with self._lock:
            return dict(self._data.get(tenant, {}))


__all__ = ["InMemoryQuotaRegistry", "QuotaRegistry", "TenantQuota"]

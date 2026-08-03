"""Residency-pinned pool selection for the scheduler (Phase 12, P-16).

The scheduler consults a :class:`PoolSelector` before it emits an
accepted :class:`~runtime_worker.RunRequest` onto the bus. The
selector's job is to answer *one* question:

    "Given this connector's :class:`~cf_core.residency.ResidencyPolicy`
    and this tenant, which runtime pool -- if any -- is this run
    allowed to land on?"

The concrete answer lives outside the scheduler binary. In
production, the control-plane API publishes a pool catalogue keyed
by region + data-class tag; in dev, an in-memory
:class:`InMemoryPoolSelector` is enough. Either way, the protocol
below is the only surface the scheduler talks to.

Failure semantics
-----------------
Selectors *must* raise :class:`cf_dlp.ResidencyViolationError` when
no compliant pool exists -- returning ``None`` is not a valid "no",
because ``target_pool=None`` on a ``RunRequest`` legally means
"connector declared no residency, any pool is fine". The scheduler
translates the exception into a typed :class:`SchedulerRateLimited`
sibling (:class:`SchedulerResidencyViolation`) so callers get a
stable error surface.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from cf_core.residency import DataClass, ResidencyPolicy
from cf_dlp.errors import ResidencyViolationError


@runtime_checkable
class PoolSelector(Protocol):
    """Resolve a runtime pool for a run submission."""

    async def select(
        self,
        *,
        tenant: str,
        connector: str,
        connector_version: str,
        policy: ResidencyPolicy | None,
    ) -> str | None:
        """Return the target pool name, or ``None`` for "any pool".

        Raises :class:`ResidencyViolationError` when no pool matches.
        """
        ...


class InMemoryPoolSelector:
    """Test-friendly selector backed by a static catalogue.

    ``pools`` maps *pool name* -> *region tag* (e.g. ``"eu-west-1"``,
    ``"cn-north-1"``). ``tenant_pools`` maps *tenant* -> *tuple of pool
    names the tenant is allowed to run on*. ``policy_lookup`` (optional)
    returns the :class:`ResidencyPolicy` for a ``(connector, version)``
    pair when the caller does not pass one; otherwise ``select`` requires
    ``policy`` to be handed in.

    Selection rule (matches the requirements doc)::

        allowed = policy.egress_pools & tenant_pools[tenant]
        if not allowed: raise ResidencyViolationError
        return sorted(allowed)[0]

    An empty ``policy.egress_pools`` means "any pool" -- the selector
    then returns the *first* pool the tenant has, so the run still
    goes somewhere deterministic.
    """

    def __init__(
        self,
        *,
        pools: Mapping[str, str],
        tenant_pools: Mapping[str, tuple[str, ...]],
    ) -> None:
        # Freeze to defensive copies.
        self._pools: dict[str, str] = dict(pools)
        self._tenant_pools: dict[str, tuple[str, ...]] = {
            k: tuple(v) for k, v in tenant_pools.items()
        }

    @property
    def pools(self) -> Mapping[str, str]:
        return self._pools

    def tenant_pools(self, tenant: str) -> tuple[str, ...]:
        return self._tenant_pools.get(tenant, ())

    async def select(
        self,
        *,
        tenant: str,
        connector: str,
        connector_version: str,  # noqa: ARG002 -- catalogue is coarse today
        policy: ResidencyPolicy | None,
    ) -> str | None:
        tenant_pool_names = self._tenant_pools.get(tenant, ())
        if not tenant_pool_names:
            raise ResidencyViolationError(
                tenant=tenant,
                connector=connector,
                wanted=(),
                available=tuple(sorted(self._pools)),
            )

        # No policy or an empty egress_pools => "any pool"; take the
        # tenant's first allowed pool.
        if policy is None or not policy.egress_pools:
            return tenant_pool_names[0]

        wanted = tuple(policy.egress_pools)
        intersect = tuple(p for p in tenant_pool_names if p in policy.egress_pools)
        if not intersect:
            raise ResidencyViolationError(
                tenant=tenant,
                connector=connector,
                wanted=wanted,
                available=tenant_pool_names,
            )

        # Sensitive data classes must land on a pool that exists in
        # the catalogue -- an unknown pool name is a config bug.
        for pool in intersect:
            if pool not in self._pools:
                raise ResidencyViolationError(
                    tenant=tenant,
                    connector=connector,
                    wanted=wanted,
                    available=tuple(sorted(self._pools)),
                )

        # Deterministic pick: sort so tests do not rely on dict order.
        return sorted(intersect)[0]


def is_sensitive(policy: ResidencyPolicy | None) -> bool:
    """True iff ``policy`` declares any regulated data class.

    Handy for callers that want to short-circuit the selector for
    non-sensitive runs -- keeps a simple hot path fast without
    changing the enforcement rules.
    """

    if policy is None:
        return False
    sensitive = {
        DataClass.CONFIDENTIAL,
        DataClass.RESTRICTED,
        DataClass.PII,
        DataClass.PHI,
        DataClass.GXP,
    }
    return bool(policy.data_classes & sensitive)


__all__ = ["InMemoryPoolSelector", "PoolSelector", "is_sensitive"]

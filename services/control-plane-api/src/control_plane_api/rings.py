"""Ring-rollout configuration for wave graduations (Phase 14).

The roadmap pins W2/W3 graduations to a **ring** — the platform admits
tenants into a wave gradually, not all at once:

- ``canary`` — a small set of designated tenants receives the new
  wave first. Failures here are cheap and reversible.
- ``early_adopters`` — a larger set that opts in.
- ``broad`` — every tenant enrolled in the wave.

This module provides a tiny, in-memory :class:`RingRoster` the
runtime plane (and the graduation router) can consult. Only
config-plane semantics live here; actual enforcement (a run blocked
for a non-canary tenant of a canary-rolled capability) is the
scheduler's job at dispatch time and lives in the runtime plane.

Kept in :mod:`control_plane_api` because it is *governance* config —
persisted alongside graduation records, not consulted on every plan
step (that call-path can cache the roster).
"""

from __future__ import annotations

from asyncio import Lock
from enum import StrEnum
from typing import Protocol

from cf_core import Wave
from pydantic import BaseModel, ConfigDict, Field


class Ring(StrEnum):
    """Rollout rings, ordered from smallest blast radius to broadest.

    Ordering is meaningful: a tenant in ``EARLY_ADOPTERS`` implicitly
    admits the ``CANARY`` set as well (a canary tenant is by definition
    still an early adopter). :func:`ring_admits` encodes this
    monotonicity.
    """

    CANARY = "canary"
    EARLY_ADOPTERS = "early_adopters"
    BROAD = "broad"


_RING_RANK: dict[Ring, int] = {
    Ring.CANARY: 0,
    Ring.EARLY_ADOPTERS: 1,
    Ring.BROAD: 2,
}


def ring_admits(current: Ring, tenant_ring: Ring) -> bool:
    """Does ``current`` (a graduation's ring) admit a tenant whose ring is ``tenant_ring``?

    A W2 graduation rolled to ``EARLY_ADOPTERS`` admits any tenant whose
    ring is ``CANARY`` or ``EARLY_ADOPTERS`` — but not ``BROAD``.
    """
    return _RING_RANK[tenant_ring] <= _RING_RANK[current]


class RingAssignment(BaseModel):
    """One tenant's ring for one (package, capability, wave)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str = Field(..., min_length=1)
    package: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    wave: Wave
    ring: Ring


class RingRoster(Protocol):
    async def assign(self, assignment: RingAssignment) -> RingAssignment: ...
    async def ring_for(
        self,
        *,
        tenant_id: str,
        package: str,
        capability: str,
        wave: Wave,
    ) -> Ring | None: ...
    async def list_for(
        self, package: str, capability: str
    ) -> list[RingAssignment]: ...


class InMemoryRingRoster:
    """In-process ring roster. Thread-safe under asyncio (single lock)."""

    def __init__(self) -> None:
        # Keyed by (tenant, package, capability, wave) -> assignment.
        self._entries: dict[tuple[str, str, str, Wave], RingAssignment] = {}
        self._lock = Lock()

    async def assign(self, assignment: RingAssignment) -> RingAssignment:
        key = (
            assignment.tenant_id,
            assignment.package,
            assignment.capability,
            assignment.wave,
        )
        async with self._lock:
            self._entries[key] = assignment
            return assignment

    async def ring_for(
        self,
        *,
        tenant_id: str,
        package: str,
        capability: str,
        wave: Wave,
    ) -> Ring | None:
        entry = self._entries.get((tenant_id, package, capability, wave))
        return entry.ring if entry else None

    async def list_for(
        self, package: str, capability: str
    ) -> list[RingAssignment]:
        return sorted(
            (
                a
                for a in self._entries.values()
                if a.package == package and a.capability == capability
            ),
            key=lambda a: (a.wave.value, a.tenant_id),
        )


__all__ = (
    "InMemoryRingRoster",
    "Ring",
    "RingAssignment",
    "RingRoster",
    "ring_admits",
)

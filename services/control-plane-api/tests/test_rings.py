"""Ring-rollout unit tests (Phase 14).

Assertions:

- ``ring_admits`` is monotonic: CANARY < EARLY_ADOPTERS < BROAD.
- ``InMemoryRingRoster.assign`` is idempotent under key
  (tenant, package, capability, wave); a later assignment replaces
  the earlier one.
- ``ring_for`` returns None for an unknown tuple.
- ``list_for`` returns every assignment for a (package, capability)
  regardless of wave, sorted deterministically.
"""

from __future__ import annotations

import pytest
from cf_core import Wave
from control_plane_api.rings import (
    InMemoryRingRoster,
    Ring,
    RingAssignment,
    ring_admits,
)


class TestRingAdmits:
    def test_canary_admits_only_canary(self) -> None:
        assert ring_admits(Ring.CANARY, Ring.CANARY)
        assert not ring_admits(Ring.CANARY, Ring.EARLY_ADOPTERS)
        assert not ring_admits(Ring.CANARY, Ring.BROAD)

    def test_early_adopters_admits_canary_and_early(self) -> None:
        assert ring_admits(Ring.EARLY_ADOPTERS, Ring.CANARY)
        assert ring_admits(Ring.EARLY_ADOPTERS, Ring.EARLY_ADOPTERS)
        assert not ring_admits(Ring.EARLY_ADOPTERS, Ring.BROAD)

    def test_broad_admits_all(self) -> None:
        assert ring_admits(Ring.BROAD, Ring.CANARY)
        assert ring_admits(Ring.BROAD, Ring.EARLY_ADOPTERS)
        assert ring_admits(Ring.BROAD, Ring.BROAD)


class TestInMemoryRingRoster:
    @pytest.fixture
    def roster(self) -> InMemoryRingRoster:
        return InMemoryRingRoster()

    async def test_assign_and_lookup(self, roster: InMemoryRingRoster) -> None:
        await roster.assign(
            RingAssignment(
                tenant_id="t1",
                package="acme",
                capability="list_accounts",
                wave=Wave.W2,
                ring=Ring.CANARY,
            )
        )
        r = await roster.ring_for(
            tenant_id="t1",
            package="acme",
            capability="list_accounts",
            wave=Wave.W2,
        )
        assert r is Ring.CANARY

    async def test_ring_for_unknown_tuple_is_none(
        self, roster: InMemoryRingRoster
    ) -> None:
        r = await roster.ring_for(
            tenant_id="nobody",
            package="acme",
            capability="list_accounts",
            wave=Wave.W2,
        )
        assert r is None

    async def test_reassign_replaces_prior_entry(
        self, roster: InMemoryRingRoster
    ) -> None:
        for ring in (Ring.CANARY, Ring.EARLY_ADOPTERS, Ring.BROAD):
            await roster.assign(
                RingAssignment(
                    tenant_id="t1",
                    package="acme",
                    capability="list_accounts",
                    wave=Wave.W2,
                    ring=ring,
                )
            )
        r = await roster.ring_for(
            tenant_id="t1",
            package="acme",
            capability="list_accounts",
            wave=Wave.W2,
        )
        assert r is Ring.BROAD

    async def test_list_for_returns_every_wave_and_tenant_sorted(
        self, roster: InMemoryRingRoster
    ) -> None:
        # Two tenants, two waves.
        await roster.assign(
            RingAssignment(
                tenant_id="t2",
                package="acme",
                capability="cap",
                wave=Wave.W3,
                ring=Ring.CANARY,
            )
        )
        await roster.assign(
            RingAssignment(
                tenant_id="t1",
                package="acme",
                capability="cap",
                wave=Wave.W2,
                ring=Ring.BROAD,
            )
        )
        await roster.assign(
            RingAssignment(
                tenant_id="t1",
                package="acme",
                capability="cap",
                wave=Wave.W3,
                ring=Ring.EARLY_ADOPTERS,
            )
        )
        entries = await roster.list_for("acme", "cap")
        assert [(e.wave.value, e.tenant_id) for e in entries] == [
            ("w2", "t1"),
            ("w3", "t1"),
            ("w3", "t2"),
        ]

    async def test_different_capability_isolated(
        self, roster: InMemoryRingRoster
    ) -> None:
        await roster.assign(
            RingAssignment(
                tenant_id="t1",
                package="acme",
                capability="cap_a",
                wave=Wave.W2,
                ring=Ring.CANARY,
            )
        )
        r = await roster.ring_for(
            tenant_id="t1",
            package="acme",
            capability="cap_b",
            wave=Wave.W2,
        )
        assert r is None


class TestModelInvariants:
    def test_ring_assignment_is_frozen(self) -> None:
        a = RingAssignment(
            tenant_id="t1",
            package="acme",
            capability="cap",
            wave=Wave.W2,
            ring=Ring.CANARY,
        )
        with pytest.raises(Exception):
            a.ring = Ring.BROAD  # type: ignore[misc]

    def test_ring_assignment_rejects_extra_fields(self) -> None:
        with pytest.raises(Exception):
            RingAssignment.model_validate(
                {
                    "tenant_id": "t1",
                    "package": "acme",
                    "capability": "cap",
                    "wave": "w2",
                    "ring": "canary",
                    "not_a_field": "boom",
                }
            )

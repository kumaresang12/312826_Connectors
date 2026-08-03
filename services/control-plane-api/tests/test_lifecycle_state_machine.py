"""Lifecycle state-machine unit tests (Phase 5.3a)."""

from __future__ import annotations

import pytest

from cf_core import PackageLifecycle
from control_plane_api.lifecycle import (
    IllegalLifecycleTransition,
    enforce_transition,
    is_deployable,
    is_legal_transition,
    legal_next_states,
)


LEGAL_EDGES = {
    (PackageLifecycle.DRAFT, PackageLifecycle.VERIFIED),
    (PackageLifecycle.VERIFIED, PackageLifecycle.DRAFT),
    (PackageLifecycle.VERIFIED, PackageLifecycle.PUBLISHED),
    (PackageLifecycle.PUBLISHED, PackageLifecycle.DEPRECATED),
    (PackageLifecycle.DEPRECATED, PackageLifecycle.RETIRED),
}


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL_EDGES, key=lambda x: (x[0].value, x[1].value)))
def test_legal_edges_are_accepted(
    current: PackageLifecycle, target: PackageLifecycle
) -> None:
    assert is_legal_transition(current, target)
    enforce_transition(current, target)  # must not raise


def _all_pairs() -> list[tuple[PackageLifecycle, PackageLifecycle]]:
    states = list(PackageLifecycle)
    return [(a, b) for a in states for b in states]


def test_illegal_edges_are_rejected() -> None:
    for a, b in _all_pairs():
        if (a, b) in LEGAL_EDGES:
            continue
        assert not is_legal_transition(a, b)
        with pytest.raises(IllegalLifecycleTransition):
            enforce_transition(a, b)


def test_noop_transition_rejected() -> None:
    """Identity transitions are illegal to keep the audit log clean."""
    for s in PackageLifecycle:
        with pytest.raises(IllegalLifecycleTransition):
            enforce_transition(s, s)


def test_retired_is_terminal() -> None:
    assert legal_next_states(PackageLifecycle.RETIRED) == frozenset()


def test_is_deployable_matches_contract() -> None:
    assert is_deployable(PackageLifecycle.DRAFT)
    assert is_deployable(PackageLifecycle.VERIFIED)
    assert is_deployable(PackageLifecycle.PUBLISHED)
    assert is_deployable(PackageLifecycle.DEPRECATED)
    assert not is_deployable(PackageLifecycle.RETIRED)

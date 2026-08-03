"""Package-version lifecycle state machine (Phase 5.3).

The allowed states live in ``cf_core.PackageLifecycle``:

    DRAFT -> VERIFIED -> PUBLISHED -> DEPRECATED -> RETIRED

Transitions can only move forward or (as an escape hatch for
mis-published versions) rewind from ``VERIFIED`` back to ``DRAFT``.
Once a version is ``RETIRED`` it is terminal: no further transitions,
and any deploy-adjacent read (``get_version_for_deploy``) returns HTTP
410 Gone. ``DEPRECATED`` is still deployable but callers get a
``Deprecation`` and ``Sunset`` header via the read path.

This module intentionally contains no I/O; it is a pure state machine
plus a projection helper. The router calls ``enforce_transition()``
before writing to the repository.
"""

from __future__ import annotations

from cf_core import PackageLifecycle


# Directed graph of legal transitions. Absent edges are illegal.
_TRANSITIONS: dict[PackageLifecycle, frozenset[PackageLifecycle]] = {
    PackageLifecycle.DRAFT: frozenset(
        {PackageLifecycle.VERIFIED}
    ),
    PackageLifecycle.VERIFIED: frozenset(
        {PackageLifecycle.DRAFT, PackageLifecycle.PUBLISHED}
    ),
    PackageLifecycle.PUBLISHED: frozenset(
        {PackageLifecycle.DEPRECATED}
    ),
    PackageLifecycle.DEPRECATED: frozenset(
        {PackageLifecycle.RETIRED}
    ),
    # RETIRED is terminal.
    PackageLifecycle.RETIRED: frozenset(),
}


class IllegalLifecycleTransition(ValueError):
    """Raised when a proposed transition is not in the legal graph.

    Carries ``current`` and ``target`` so the caller can render a
    useful error message without re-parsing anything.
    """

    def __init__(
        self,
        *,
        current: PackageLifecycle,
        target: PackageLifecycle,
    ) -> None:
        super().__init__(
            f"illegal lifecycle transition: {current.value!r} -> {target.value!r}"
        )
        self.current = current
        self.target = target


def legal_next_states(current: PackageLifecycle) -> frozenset[PackageLifecycle]:
    """Return the set of states reachable in one step from ``current``."""
    return _TRANSITIONS.get(current, frozenset())


def is_legal_transition(
    current: PackageLifecycle, target: PackageLifecycle
) -> bool:
    """Return True when ``current -> target`` is a legal one-step move."""
    return target in legal_next_states(current)


def enforce_transition(
    current: PackageLifecycle, target: PackageLifecycle
) -> None:
    """Raise ``IllegalLifecycleTransition`` if the move is illegal.

    No-op transitions (``current == target``) are also rejected so the
    audit log doesn't accumulate identity writes.
    """
    if current == target:
        raise IllegalLifecycleTransition(current=current, target=target)
    if not is_legal_transition(current, target):
        raise IllegalLifecycleTransition(current=current, target=target)


def is_deployable(state: PackageLifecycle) -> bool:
    """Whether a version in ``state`` can back a new deployment.

    * ``RETIRED`` blocks new deployments (returns 410 Gone at the API).
    * All other states are deployable; ``DEPRECATED`` is deployable
      but surfaces sunset / deprecation headers to the client.
    """
    return state != PackageLifecycle.RETIRED


__all__ = [
    "IllegalLifecycleTransition",
    "enforce_transition",
    "is_deployable",
    "is_legal_transition",
    "legal_next_states",
]

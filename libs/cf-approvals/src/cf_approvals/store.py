"""Approval store protocol + in-memory reference implementation.

The store is the durable state the approvals service reads and writes:
one pending :class:`ApprovalRequest` per outstanding decision, plus the
:class:`ApprovalDecision` once it lands. The protocol is intentionally
narrow so a Postgres adapter (Phase 11 slice, gated by the
``[postgres]`` extra) drops in without touching the service code.

Concurrency semantics
---------------------

* :meth:`ApprovalStore.record_decision` MUST be atomic: two concurrent
  ``grant`` and ``deny`` calls for the same id resolve to exactly one
  winner; the loser raises
  :class:`cf_approvals.errors.ApprovalAlreadyDecidedError`.
* :meth:`ApprovalStore.mark_channel_failed` is idempotent so retrying a
  failed publication never corrupts state.

The in-memory implementation uses an ``asyncio.Lock`` and satisfies
both properties; the Postgres adapter will use ``SELECT ... FOR UPDATE``
on the row.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from cf_approvals.errors import (
    ApprovalAlreadyDecidedError,
    ApprovalNotFoundError,
)
from cf_approvals.models import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)


@runtime_checkable
class ApprovalStore(Protocol):
    """Durable state backing :mod:`services.approvals`."""

    async def list(
        self,
        *,
        state: ApprovalStatus | None = None,
        tenant: str | None = None,
        limit: int = 100,
    ) -> tuple[ApprovalRequest, ...]:
        """Return approval requests, newest first.

        ``state`` filters by :class:`ApprovalStatus`; ``None`` matches
        any. ``tenant`` narrows to a single tenant scope. ``limit`` is
        a defensive cap (default 100) so a runaway console query
        can't return a five-figure list — the router surfaces a
        follow-up ``cursor`` in a later slice.

        Optional on the Protocol so backends written before Phase B
        keep working; call sites (only the approvals list endpoint
        today) MUST call ``getattr(store, 'list', None)`` if they
        need to work against a legacy backend.
        """

    async def create(self, request: ApprovalRequest) -> None:
        """Persist a new pending :class:`ApprovalRequest`.

        Idempotent on ``request_id``: writing the same request twice
        is a no-op so retried publications don't duplicate rows.
        """

    async def get(self, request_id: str) -> ApprovalRequest:
        """Return the persisted request or raise :class:`ApprovalNotFoundError`."""

    async def get_decision(self, request_id: str) -> ApprovalDecision | None:
        """Return the recorded decision, or ``None`` while pending."""

    async def get_decisions(
        self, request_ids: Sequence[str]
    ) -> Mapping[str, ApprovalDecision]:
        """Return the recorded decisions for ``request_ids``, keyed by id.

        Ids with no decision are simply absent from the mapping. Exists so a
        list endpoint can report *what happened* to each request without one
        round-trip per row: ``status`` alone only says ``decided``, and the
        outcome that distinguishes a grant from a deny lives in the decision.

        Optional on the Protocol, like :meth:`list` — call sites must tolerate
        its absence on a backend written before this was added.
        """

    async def record_decision(self, decision: ApprovalDecision) -> ApprovalRequest:
        """Atomically transition the request from pending to decided.

        Returns the updated :class:`ApprovalRequest` (now
        ``status=DECIDED``). Raises
        :class:`ApprovalAlreadyDecidedError` on the second concurrent
        writer.
        """

    async def mark_channel_failed(self, request_id: str) -> ApprovalRequest:
        """Idempotently mark the request as undeliverable.

        The runtime treats ``CHANNEL_FAILED`` requests as denies so a
        totally-offline Teams tenant never silently approves a
        privileged action.
        """

    async def sweep_expired(
        self, now: datetime | None = None
    ) -> tuple[ApprovalDecision, ...]:
        """Convert every ``pending`` request past its ``expires_at``
        into a ``TIMED_OUT`` decision.

        Returns the freshly-recorded decisions so the service can
        publish ``approval.denied`` events for them.
        """


class InMemoryApprovalStore:
    """Reference :class:`ApprovalStore` for tests and single-process dev.

    Not durable across restarts. Not intended for production; the
    Postgres adapter (Phase 11 slice 11.2) is the real one.
    """

    __slots__ = ("_decisions", "_lock", "_requests")

    def __init__(self) -> None:
        self._requests: dict[str, ApprovalRequest] = {}
        self._decisions: dict[str, ApprovalDecision] = {}
        self._lock = asyncio.Lock()

    async def create(self, request: ApprovalRequest) -> None:
        async with self._lock:
            existing = self._requests.get(request.request_id)
            if existing is not None:
                # Idempotent: identical bodies collide silently, differing
                # bodies indicate a producer bug and are refused.
                if existing == request:
                    return
                raise ApprovalAlreadyDecidedError(
                    f"approval {request.request_id!r} already exists with a different body"
                )
            self._requests[request.request_id] = request

    async def get(self, request_id: str) -> ApprovalRequest:
        async with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                raise ApprovalNotFoundError(f"approval {request_id!r} not found")
            return request

    async def get_decision(self, request_id: str) -> ApprovalDecision | None:
        async with self._lock:
            return self._decisions.get(request_id)

    async def get_decisions(
        self, request_ids: Sequence[str]
    ) -> Mapping[str, ApprovalDecision]:
        async with self._lock:
            return {
                rid: self._decisions[rid]
                for rid in request_ids
                if rid in self._decisions
            }

    async def record_decision(self, decision: ApprovalDecision) -> ApprovalRequest:
        async with self._lock:
            request = self._requests.get(decision.request_id)
            if request is None:
                raise ApprovalNotFoundError(
                    f"approval {decision.request_id!r} not found"
                )
            if request.status is not ApprovalStatus.PENDING:
                raise ApprovalAlreadyDecidedError(
                    f"approval {decision.request_id!r} is already {request.status.value}"
                )
            self._decisions[decision.request_id] = decision
            updated = request.model_copy(update={"status": ApprovalStatus.DECIDED})
            self._requests[decision.request_id] = updated
            return updated

    async def mark_channel_failed(self, request_id: str) -> ApprovalRequest:
        async with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                raise ApprovalNotFoundError(f"approval {request_id!r} not found")
            if request.status is ApprovalStatus.CHANNEL_FAILED:
                return request
            if request.status is ApprovalStatus.DECIDED:
                # Decided wins over channel_failed; leave it alone.
                return request
            updated = request.model_copy(update={"status": ApprovalStatus.CHANNEL_FAILED})
            self._requests[request_id] = updated
            return updated

    async def list(
        self,
        *,
        state: ApprovalStatus | None = None,
        tenant: str | None = None,
        limit: int = 100,
    ) -> tuple[ApprovalRequest, ...]:
        async with self._lock:
            items = list(self._requests.values())
        if state is not None:
            items = [r for r in items if r.status is state]
        if tenant is not None:
            items = [r for r in items if r.tenant == tenant]
        # Newest first — matches how the console renders the queue.
        items.sort(key=lambda r: r.created_at, reverse=True)
        return tuple(items[:limit])

    async def sweep_expired(
        self, now: datetime | None = None
    ) -> tuple[ApprovalDecision, ...]:
        cutoff = now if now is not None else datetime.now(UTC)
        expired: list[ApprovalDecision] = []
        async with self._lock:
            for rid, request in list(self._requests.items()):
                if request.status is not ApprovalStatus.PENDING:
                    continue
                if request.expires_at > cutoff:
                    continue
                decision = ApprovalDecision(
                    request_id=rid,
                    outcome=ApprovalOutcome.TIMED_OUT,
                    approver_subject=None,
                    decided_at=cutoff,
                    reason="expired before a decision was recorded",
                )
                self._decisions[rid] = decision
                self._requests[rid] = request.model_copy(
                    update={"status": ApprovalStatus.DECIDED}
                )
                expired.append(decision)
        return tuple(expired)


__all__ = [
    "ApprovalStore",
    "InMemoryApprovalStore",
]

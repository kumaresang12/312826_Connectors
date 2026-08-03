"""Run registry — tracks in-flight runs and idempotency-key replays.

The registry is deliberately in-memory: durable state lives in the
runtime plane (Kafka topics, checkpoint store). This registry only
needs to remember *pending* dispatches long enough for callers to poll
their handle and for replays of the same idempotency key to resolve to
the same ``run_id``.

Backends are pluggable via the ``RunRegistry`` Protocol so a Redis or
Postgres implementation can drop in later without touching the router.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from northbound_rest.schemas import RunView


@runtime_checkable
class RunRegistry(Protocol):
    """Minimal surface the router needs."""

    async def lookup_idempotent(
        self, *, tenant: str, connection_id: str, capability: str, key: str
    ) -> RunView | None:  # pragma: no cover - protocol
        ...

    async def register(self, run: RunView) -> None:  # pragma: no cover - protocol
        ...

    async def get(self, run_id: str) -> RunView | None:  # pragma: no cover - protocol
        ...

    async def update(self, run: RunView) -> None:  # pragma: no cover - protocol
        ...


class InMemoryRunRegistry:
    """Default backend. Safe for a single-process northbound-rest node.

    Idempotency scope is ``(tenant, connection_id, capability, key)``
    which matches how the runtime worker's ``RunRequest.idempotency_key``
    is scoped. Two different capabilities with the same key are treated
    as distinct requests (correct: different side-effects).
    """

    def __init__(self) -> None:
        self._by_run_id: dict[str, RunView] = {}
        self._by_idem: dict[tuple[str, str, str, str], str] = {}
        self._lock = asyncio.Lock()

    async def lookup_idempotent(
        self, *, tenant: str, connection_id: str, capability: str, key: str
    ) -> RunView | None:
        async with self._lock:
            run_id = self._by_idem.get((tenant, connection_id, capability, key))
            if run_id is None:
                return None
            return self._by_run_id.get(run_id)

    async def register(self, run: RunView) -> None:
        async with self._lock:
            self._by_run_id[run.run_id] = run
            self._by_idem[
                (run.tenant, run.connection_id, run.capability, run.idempotency_key)
            ] = run.run_id

    async def get(self, run_id: str) -> RunView | None:
        async with self._lock:
            return self._by_run_id.get(run_id)

    async def update(self, run: RunView) -> None:
        async with self._lock:
            if run.run_id not in self._by_run_id:
                raise KeyError(run.run_id)
            self._by_run_id[run.run_id] = run


def utcnow() -> datetime:
    """Timezone-aware ``now`` — kept here so tests can monkeypatch it."""
    return datetime.now(UTC)


__all__ = ["InMemoryRunRegistry", "RunRegistry", "utcnow"]

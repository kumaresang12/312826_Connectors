"""Checkpoint handle protocol and in-memory fake.

`CheckpointHandle` is the write-side counterpart of `cf_core.Checkpoint`:
the runtime injects a handle into `RunContext`, connectors call
`persist(...)` after each batch, and on retry the runtime resumes by
calling `load()` before invoking `execute()` again.

Semantics
---------
- **Monotonic sequence.** Each call to `persist` must supply a
  strictly increasing ``sequence`` for the same
  ``(plan_id, partition_key)``. The handle raises `ValueError` if a
  caller regresses — this is how we catch bugs early rather than
  silently corrupting checkpoints.
- **Latest-wins.** `load()` returns the highest-sequence checkpoint
  for a partition, or `None` if the connector has not persisted one
  yet for this run.

The real, SQL-backed implementation lands in Slice 2.5. This module
provides the Protocol and an in-memory fake so Slice 2.1 tests (and
any connector-side unit tests) can exercise the plumbing without a
database.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from cf_core import Checkpoint


@runtime_checkable
class CheckpointHandle(Protocol):
    """Runtime-provided handle for persisting and loading checkpoints."""

    async def load(
        self, *, plan_id: str, partition_key: str
    ) -> Checkpoint | None:  # pragma: no cover - protocol
        """Return the latest persisted checkpoint for the partition, or None."""
        ...

    async def persist(self, checkpoint: Checkpoint) -> None:  # pragma: no cover - protocol
        """Durably store `checkpoint`. Must reject out-of-order sequences."""
        ...


class InMemoryCheckpointHandle:
    """In-process fake used by tests and dry-run drivers."""

    __slots__ = ("_by_partition",)

    def __init__(self) -> None:
        self._by_partition: dict[tuple[str, str], Checkpoint] = {}

    async def load(self, *, plan_id: str, partition_key: str) -> Checkpoint | None:
        return self._by_partition.get((plan_id, partition_key))

    async def persist(self, checkpoint: Checkpoint) -> None:
        key = (checkpoint.plan_id, checkpoint.partition_key)
        existing = self._by_partition.get(key)
        if existing is not None and checkpoint.sequence <= existing.sequence:
            raise ValueError(
                "checkpoint sequence must be strictly increasing: "
                f"got {checkpoint.sequence}, previous {existing.sequence}"
            )
        self._by_partition[key] = checkpoint

    # Test-only helper.
    def snapshot(self) -> dict[tuple[str, str], Checkpoint]:
        return dict(self._by_partition)


__all__ = ["CheckpointHandle", "InMemoryCheckpointHandle"]

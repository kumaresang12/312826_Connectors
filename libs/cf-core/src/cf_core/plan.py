"""ExecutionPlan — output of plan(), input to execute()."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from cf_core._base import CFModel


class PlanPartition(CFModel):
    """A single unit of parallelisable work within a plan.

    `key` is opaque to the runtime; the connector uses it (and the
    associated `bounds`) to know which slice of data to read/write.
    Checkpoints are keyed by partition, so partitions must be stable
    across retries of the same plan.
    """

    key: str = Field(..., min_length=1, max_length=256)
    bounds: dict[str, Any] = Field(default_factory=dict)
    estimated_records: int | None = Field(default=None, ge=0)


class ExecutionPlan(CFModel):
    """A serialisable description of the work `execute()` will perform."""

    plan_id: str = Field(..., min_length=1, max_length=128)
    capability: str = Field(..., pattern=r"^[a-z][a-z0-9_]{1,62}[a-z0-9]$")
    partitions: tuple[PlanPartition, ...] = Field(default_factory=tuple)

    batch_size: int | None = Field(default=None, gt=0)
    rate_limit_per_second: float | None = Field(default=None, gt=0)

    # Free-form connector-specific hints (e.g. a SQL WHERE clause).
    hints: dict[str, Any] = Field(default_factory=dict)

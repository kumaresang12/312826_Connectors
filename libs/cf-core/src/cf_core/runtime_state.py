"""Runtime state — the lifecycle of one in-flight run."""

from __future__ import annotations

from enum import StrEnum


class RuntimeState(StrEnum):
    """States a single run can be in.

    Transitions are enforced by the scheduler:
      PENDING -> RUNNING -> {SUCCEEDED, FAILED, CANCELLED}
      RUNNING -> RETRYING -> RUNNING
      RUNNING -> DLQ (terminal failure with DLQ-eligible input)
    """

    PENDING = "pending"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DLQ = "dlq"

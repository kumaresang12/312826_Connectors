"""retry-orchestrator (A-P2).

Self-healing retry loop for the runtime execution path: consumes
``cf.results.*``, re-enqueues ``retryable_error`` runs with capped
exponential backoff, and dead-letters on exhaustion.

The public surface is intentionally small — the pure decision core and
the domain model — so tests and the composition root can import them
without pulling in Kafka / SQLAlchemy.
"""

from __future__ import annotations

from retry_orchestrator.core import RetryDecision, decide_retry
from retry_orchestrator.store import PendingRun

__all__ = ["PendingRun", "RetryDecision", "decide_retry"]

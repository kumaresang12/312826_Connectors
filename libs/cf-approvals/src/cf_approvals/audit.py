"""Audit-plane primitives for approvals.

The approvals service and the runtime-worker gate both need to record
who approved what, which SoD tags were evaluated, and which credential
lease was minted. Rather than reach into the control plane's
:mod:`control_plane_api.audit` module (which would create a
service-to-service dependency), Phase 11 defines a small
:class:`AuditSink` protocol here and lets each caller wire its own
sink -- the same shape a Postgres-backed sink in the control plane
would implement.

Two records:

* :class:`ApprovalAuditEvent` -- one row per grant / deny / timeout.
* :class:`CredentialLeaseAuditEvent` -- one row per JIT mint / revoke.

Both are frozen :class:`cf_core.CFModel` s so they can be serialised
onto the bus verbatim.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from cf_core._base import CFModel
from pydantic import Field


class CredentialLeaseAction(StrEnum):
    """What happened to a JIT credential lease."""

    MINTED = "minted"
    REVOKED = "revoked"


class ApprovalAuditEvent(CFModel):
    """One row per approval decision."""

    request_id: str = Field(..., min_length=1)
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    gate: str = Field(..., min_length=1)
    outcome: str = Field(..., min_length=1)
    approver_subject: str | None = None
    sod_tags_evaluated: tuple[str, ...] = ()
    reason: str | None = None
    decided_at: datetime


class CredentialLeaseAuditEvent(CFModel):
    """One row per JIT mint / revoke, chained back to the approval."""

    request_id: str = Field(..., min_length=1)
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    lease_id: str | None = None
    action: CredentialLeaseAction
    kind: str = Field(..., min_length=1)
    at: datetime


@runtime_checkable
class AuditSink(Protocol):
    """Where audit events for the approval plane are recorded.

    The approvals service and the runtime-worker gate hold a reference
    to one of these. Production wires a Postgres-backed sink; tests
    wire :class:`InMemoryAuditSink`.
    """

    async def record_approval(self, event: ApprovalAuditEvent) -> None:
        """Persist one approval-decision audit row."""

    async def record_credential_lease(
        self, event: CredentialLeaseAuditEvent
    ) -> None:
        """Persist one credential-lease audit row."""


class InMemoryAuditSink:
    """Reference sink -- keeps rows in a list for tests to inspect."""

    __slots__ = ("credential_events", "approval_events")

    def __init__(self) -> None:
        self.approval_events: list[ApprovalAuditEvent] = []
        self.credential_events: list[CredentialLeaseAuditEvent] = []

    async def record_approval(self, event: ApprovalAuditEvent) -> None:
        self.approval_events.append(event)

    async def record_credential_lease(
        self, event: CredentialLeaseAuditEvent
    ) -> None:
        self.credential_events.append(event)


class NullAuditSink:
    """Silent sink -- default when nothing is wired.

    Preserves pre-Phase-11 behaviour (no audit rows appear), so the
    approvals service can start up without an audit backend configured.
    """

    async def record_approval(self, event: ApprovalAuditEvent) -> None:
        return None

    async def record_credential_lease(
        self, event: CredentialLeaseAuditEvent
    ) -> None:
        return None


__all__ = [
    "ApprovalAuditEvent",
    "AuditSink",
    "CredentialLeaseAction",
    "CredentialLeaseAuditEvent",
    "InMemoryAuditSink",
    "NullAuditSink",
]

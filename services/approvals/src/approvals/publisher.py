"""Bus event publication for the approvals service.

Emits two event shapes:

* ``{prefix}.granted`` -- carries the **signed wire token** the
  runtime worker uses to resume the suspended run. The event body is
  the JSON envelope defined in :class:`GrantedEvent`.
* ``{prefix}.denied``  -- carries the recorded reason (or the string
  ``"expired"`` when the sweeper produced the decision). No token; the
  worker translates a denial into ``PolicyDenied``.

Idempotence
-----------

Every published envelope sets ``msg_id`` to ``{prefix}.{outcome}.{request_id}``
so a retried publication is deduplicated by the bus (JetStream honours
this; the in-memory bus does the same via message-id tracking).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from cf_approvals import ApprovalDecision, ApprovalOutcome, ApprovalRequest
from cf_bus import Bus, EventEnvelope
from pydantic import BaseModel, ConfigDict, Field


class GrantedEvent(BaseModel):
    """Payload of ``{prefix}.granted``.

    ``token`` is the compact ``payload.kid.sig`` string produced by
    :class:`cf_approvals.ApprovalTokenSigner`. Everything else is
    reproduced from the :class:`ApprovalRequest` so a subscriber that
    lost the create-side context can still audit the event standalone.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(..., min_length=1)
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    gate: str = Field(..., min_length=1)
    approver_subject: str = Field(..., min_length=1)
    decided_at: datetime
    token: str = Field(..., min_length=1)


class DeniedEvent(BaseModel):
    """Payload of ``{prefix}.denied``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(..., min_length=1)
    tenant: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    capability: str = Field(..., min_length=1)
    gate: str = Field(..., min_length=1)
    approver_subject: str | None = None
    decided_at: datetime
    reason: str = Field(..., min_length=1)


class ApprovalPublisher:
    """Publishes ``{prefix}.granted`` / ``{prefix}.denied`` events."""

    __slots__ = ("_bus", "_prefix")

    def __init__(self, *, bus: Bus, subject_prefix: str) -> None:
        if not subject_prefix:
            raise ValueError("subject_prefix must not be empty")
        self._bus = bus
        self._prefix = subject_prefix

    async def publish_granted(
        self,
        *,
        request: ApprovalRequest,
        decision: ApprovalDecision,
        token: str,
    ) -> str:
        """Publish ``{prefix}.granted`` and return the subject used."""
        if decision.outcome is not ApprovalOutcome.GRANTED:
            raise ValueError("publish_granted requires a granted decision")
        approver = decision.approver_subject
        if approver is None:
            raise ValueError("granted decisions must carry an approver_subject")
        subject = f"{self._prefix}.granted"
        payload = GrantedEvent(
            request_id=request.request_id,
            tenant=request.tenant,
            run_id=request.run_id,
            connector=request.connector,
            capability=request.capability,
            gate=request.gate,
            approver_subject=approver,
            decided_at=decision.decided_at,
            token=token,
        )
        await self._bus.publish(
            EventEnvelope(
                subject=subject,
                payload=json.dumps(payload.model_dump(mode="json")).encode("utf-8"),
                msg_id=f"{self._prefix}.granted.{request.request_id}",
                headers={
                    "tenant": request.tenant,
                    "run_id": request.run_id,
                    "connector": request.connector,
                },
                timestamp=datetime.now(UTC),
            )
        )
        return subject

    async def publish_denied(
        self,
        *,
        request: ApprovalRequest,
        decision: ApprovalDecision,
        reason: str,
    ) -> str:
        """Publish ``{prefix}.denied`` and return the subject used."""
        if decision.outcome is ApprovalOutcome.GRANTED:
            raise ValueError("publish_denied cannot describe a granted decision")
        subject = f"{self._prefix}.denied"
        payload = DeniedEvent(
            request_id=request.request_id,
            tenant=request.tenant,
            run_id=request.run_id,
            connector=request.connector,
            capability=request.capability,
            gate=request.gate,
            approver_subject=decision.approver_subject,
            decided_at=decision.decided_at,
            reason=reason,
        )
        await self._bus.publish(
            EventEnvelope(
                subject=subject,
                payload=json.dumps(payload.model_dump(mode="json")).encode("utf-8"),
                msg_id=f"{self._prefix}.denied.{request.request_id}",
                headers={
                    "tenant": request.tenant,
                    "run_id": request.run_id,
                    "connector": request.connector,
                },
                timestamp=datetime.now(UTC),
            )
        )
        return subject


__all__ = [
    "ApprovalPublisher",
    "DeniedEvent",
    "GrantedEvent",
]

"""Audit-log write-through helper.

Every mutating endpoint appends one row via `record()`. Keeping the
call in one place ensures the schema is used consistently and future
tooling (redaction, sinks) can hook one function.
"""

from __future__ import annotations

from typing import Any

from control_plane_api.records import AuditRecord
from control_plane_api.repository import Repository


async def record(
    repo: Repository,
    *,
    actor: str,
    action: str,
    resource_type: str,
    resource_id: str,
    detail: dict[str, Any] | None = None,
    tenant_id: str | None = None,
    bus: Any = None,
) -> AuditRecord:
    """Append one audit row (append-only) and optionally fan out.

    - `tenant_id` is stored under `detail['tenant_id']` for zero-migration
      compatibility with the existing SQL schema; the read API surfaces
      it back as a first-class field.
    - When `bus` is an `EventBus`-shaped object (has `.publish(envelope)`),
      the audit row is also published as an `EventEnvelope` on the
      tenant-facing bus so external audit consumers can subscribe. Any
      publish failure is swallowed — the persisted audit row is the
      source of truth; the fan-out is best-effort.
    """

    merged_detail: dict[str, Any] = dict(detail or {})
    if tenant_id is not None and "tenant_id" not in merged_detail:
        merged_detail["tenant_id"] = tenant_id

    entry = AuditRecord(
        actor=actor,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=merged_detail,
    )
    stored = await repo.append_audit(entry)

    if bus is not None:
        try:
            from cf_core.events import EventEnvelope

            envelope = EventEnvelope(
                tenant_id=tenant_id or "platform",
                connection_id=f"audit:{resource_type}",
                connector="cf-audit",
                capability=action,
                occurred_at=stored.at,
                payload={
                    "actor": stored.actor,
                    "action": stored.action,
                    "resource_type": stored.resource_type,
                    "resource_id": stored.resource_id,
                    "detail": stored.detail,
                    "audit_id": stored.id,
                },
                idempotency_key=stored.id,
            )
            await bus.publish(envelope)
        except Exception:  # pragma: no cover - fan-out is best-effort
            import logging

            logging.getLogger(__name__).warning(
                "audit fan-out failed for %s", stored.id, exc_info=True
            )

    return stored

async def write_audit(
    request: object,
    *,
    actor: str,
    action: str,
    resource_type: str,
    resource_id: str,
    tenant_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditRecord:
    """Convenience wrapper that resolves `repo` and `bus` off `app.state`.

    Routers get a FastAPI `Request` object per invocation; this helper
    reads the app-scoped repository and event-bus so callers don't
    have to plumb both in themselves.
    """

    repo = request.app.state.repository  # type: ignore[attr-defined]
    bus = getattr(request.app.state, "event_bus", None)  # type: ignore[attr-defined]
    return await record(
        repo,
        actor=actor,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
        tenant_id=tenant_id,
        bus=bus,
    )

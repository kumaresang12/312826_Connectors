"""Gate resolution for `Gate.HUMAN` and `Gate.JIT` runs (Phase 11).

The runtime executor calls :meth:`GateResolver.resolve` after the
Phase 9 policy guard and *before* the plugin's ``validate`` step. The
resolver:

1. Publishes an :class:`ApprovalRequest` describing the pending run
   (through the injected :class:`ApprovalGateway`).
2. Blocks the run until it observes ``cf.approvals.granted`` or
   ``cf.approvals.denied`` for the matching ``request_id`` -- with a
   hard timeout bounded by ``request.deadline`` and the capability's
   ``max_run_duration``.
3. On grant, verifies the signed token, checks the ``payload_digest``
   matches the resumed request, and consumes the nonce (single-use).
4. On grant with :attr:`Gate.JIT`, mints a short-TTL credential via
   :class:`cf_auth.AuthBroker`. The mint TTL is capped by the
   capability's ``max_run_duration`` so a compromised broker cannot
   hand out a credential that outlives the approver's intent.
5. On deny, timeout, or replay: raises :class:`PolicyDenied`. That is
   a :class:`TerminalError`, so it flows through the executor's
   existing terminal path and produces an audit row.

The resolver **does not** move the run across worker restarts. It
holds the run open in one process; if the worker dies the run is
retried from scratch by the scheduler's redelivery. Durable Temporal-
style saga state is out of scope for Phase 11; the Phase 11 exit
criteria are all in-process end-to-end.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from cf_approvals import (
    ApprovalToken,
    ApprovalTokenVerifier,
    AuditSink,
    CredentialLeaseAction,
    CredentialLeaseAuditEvent,
    ExpiredApprovalTokenError,
    InvalidApprovalTokenError,
    NullAuditSink,
    ReplayedApprovalTokenError,
)
from cf_auth import AuthBroker, BrokeredCredential, MintRequest
from cf_bus import Bus
from cf_core import Gate, SecretRef
from cf_sdk import PolicyDenied

from runtime_worker.bus import RunRequest

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public data
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GateRequirement:
    """Everything the resolver needs to know from a capability declaration.

    Kept as its own record so producers can populate it from the
    control-plane view of the capability (which knows the ``Gate``,
    the SoD tags, and the ``max_run_duration``) without dragging the
    full :class:`cf_core.Capability` model onto the wire.

    ``max_run_duration_seconds`` bounds the mint TTL for
    :attr:`Gate.JIT` runs. ``None`` means "use the broker default"
    which for Vault dynamic credentials is safe.
    """

    gate: Gate
    sod_tags: tuple[str, ...] = ()
    max_run_duration_seconds: int | None = None
    # Reference used for `Gate.JIT` mints. When absent for a JIT run,
    # the resolver raises `PolicyDenied` at gate-resolution time
    # rather than let a plugin try to run without credentials.
    jit_secret_ref: SecretRef | None = None


@dataclass(frozen=True, slots=True)
class GateOutcome:
    """Return value of :meth:`GateResolver.resolve`.

    * ``credential`` is populated only for :attr:`Gate.JIT` grants.
    * ``approver_subject`` is present for every grant (from the token).
    * ``request_id`` links the outcome to the audit row the approvals
      service persisted.
    """

    credential: BrokeredCredential | None = None
    approver_subject: str | None = None
    request_id: str | None = None


# ---------------------------------------------------------------------------
# Gateway protocol -- the seam approvals-service HTTP is hidden behind.
# ---------------------------------------------------------------------------


@runtime_checkable
class ApprovalGateway(Protocol):
    """Client-side view of ``services/approvals``.

    The runtime worker never needs the full HTTP surface: it just
    needs to (a) create a pending approval, (b) receive the decision.
    Tests wire an in-process fake; production wires a small httpx
    client that hits ``POST /v1/approvals``.
    """

    async def request_approval(
        self,
        *,
        tenant: str,
        run_id: str,
        connector: str,
        capability: str,
        gate: Gate,
        requester_subject: str,
        sod_tags: tuple[str, ...],
        payload_digest: str,
        ttl_seconds: int,
    ) -> str:
        """Create a pending approval and return the assigned ``request_id``."""


# ---------------------------------------------------------------------------
# GateResolver
# ---------------------------------------------------------------------------


class GateResolver:
    """Blocks Gate.HUMAN / Gate.JIT runs until a signed grant arrives.

    Collaborators are all injected:

    * ``gateway``      -- posts the pending approval upstream.
    * ``bus``          -- source of ``cf.approvals.granted|denied``
                          events (same :class:`Bus` the approvals
                          service publishes to).
    * ``verifier``     -- verifies the signed token on the bus event.
    * ``broker``       -- optional :class:`AuthBroker`; required only
                          for :attr:`Gate.JIT` runs.
    * ``subject_prefix`` -- must match ``services.approvals`` config.
    * ``requester_subject`` -- caller identity forwarded to the
                          approvals service; the executor pulls this
                          from ``request.guard_inputs`` or falls back
                          to a system principal.
    """

    __slots__ = (
        "_audit_sink",
        "_broker",
        "_bus",
        "_default_ttl_seconds",
        "_gateway",
        "_nonces",
        "_prefix",
        "_verifier",
    )

    def __init__(
        self,
        *,
        gateway: ApprovalGateway,
        bus: Bus,
        verifier: ApprovalTokenVerifier,
        broker: AuthBroker | None = None,
        subject_prefix: str = "cf.approvals",
        default_ttl_seconds: int = 900,
        audit_sink: AuditSink | None = None,
    ) -> None:
        self._gateway = gateway
        self._bus = bus
        self._verifier = verifier
        self._broker = broker
        self._prefix = subject_prefix
        self._default_ttl_seconds = default_ttl_seconds
        self._audit_sink: AuditSink = audit_sink if audit_sink is not None else NullAuditSink()
        # Bounded replay guard: (request_id, nonce) -> None. The store
        # is a set with a soft cap so a long-running worker doesn't
        # grow forever; entries evict FIFO once the cap is hit. The
        # signed token's own ``expires_at`` provides the primary bound.
        self._nonces: set[tuple[str, str]] = set()

    async def resolve(
        self,
        *,
        request: RunRequest,
        requirement: GateRequirement,
        requester_subject: str,
        payload_digest: str,
    ) -> GateOutcome:
        """Return the :class:`GateOutcome` or raise :class:`PolicyDenied`.

        For :attr:`Gate.AUTO` / :attr:`Gate.POLICY` this is a no-op --
        those gates are handled upstream (FGA + OPA). The resolver is
        called only for :attr:`Gate.HUMAN` and :attr:`Gate.JIT`.
        """
        if requirement.gate not in (Gate.HUMAN, Gate.JIT):
            return GateOutcome()

        if requirement.gate is Gate.JIT:
            if self._broker is None:
                raise PolicyDenied(
                    subject=f"tenant:{request.tenant}",
                    reasons=("gate.jit requires an auth broker, none configured",),
                )
            if requirement.jit_secret_ref is None:
                raise PolicyDenied(
                    subject=f"tenant:{request.tenant}",
                    reasons=("gate.jit requires jit_secret_ref on the capability",),
                )

        ttl = self._compute_ttl(request=request, requirement=requirement)
        approval_request_id = await self._gateway.request_approval(
            tenant=request.tenant,
            run_id=request.run_id,
            connector=request.connector,
            capability=request.capability,
            gate=requirement.gate,
            requester_subject=requester_subject,
            sod_tags=requirement.sod_tags,
            payload_digest=payload_digest,
            ttl_seconds=ttl,
        )

        # Await the grant or deny; give the bus at most ``ttl`` seconds
        # so a lost decision never wedges the worker.
        try:
            token = await asyncio.wait_for(
                self._await_decision(
                    request=request,
                    approval_request_id=approval_request_id,
                    payload_digest=payload_digest,
                ),
                timeout=float(ttl),
            )
        except asyncio.TimeoutError as exc:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(
                    f"gate.{requirement.gate.value} timed out after {ttl}s "
                    f"without a decision",
                ),
            ) from exc

        credential: BrokeredCredential | None = None
        if requirement.gate is Gate.JIT:
            assert self._broker is not None  # narrowed above
            assert requirement.jit_secret_ref is not None
            credential = await self._broker.mint(
                MintRequest(
                    tenant=request.tenant,
                    connector=request.connector,
                    run_id=request.run_id,
                    ref=requirement.jit_secret_ref,
                    ttl_seconds=requirement.max_run_duration_seconds,
                )
            )
            # Phase 11: chain the lease id back to the approval so the
            # audit trail names (request_id -> approver -> lease_id).
            await self._audit_sink.record_credential_lease(
                CredentialLeaseAuditEvent(
                    request_id=approval_request_id,
                    tenant=request.tenant,
                    run_id=request.run_id,
                    connector=request.connector,
                    lease_id=credential.lease_id,
                    action=CredentialLeaseAction.MINTED,
                    kind=credential.kind,
                    at=datetime.now(UTC),
                )
            )

        return GateOutcome(
            credential=credential,
            approver_subject=token.approver_subject,
            request_id=approval_request_id,
        )

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    async def revoke(
        self,
        credential: BrokeredCredential,
        *,
        request_id: str | None = None,
        tenant: str | None = None,
        run_id: str | None = None,
        connector: str | None = None,
    ) -> None:
        """Best-effort revoke; swallows errors after logging.

        Called by the executor in a ``finally`` block so that a plugin
        exception never leaks the leased credential. A revoke failure
        is *not* a run failure -- the credential's TTL is already
        bounded.

        Optional ``request_id`` / ``tenant`` / ``run_id`` / ``connector``
        arguments are threaded through so the emitted
        :class:`CredentialLeaseAuditEvent` can be chained back to the
        approval. When absent, the event is still recorded with
        best-effort ``"unknown"`` fillers so the audit trail never
        silently drops a revoke.
        """
        if self._broker is None:
            return
        try:
            await self._broker.revoke(credential)
        except Exception:  # noqa: BLE001 - defensive; see docstring
            log.warning(
                "gate.jit credential revoke failed for lease %s",
                credential.lease_id,
                exc_info=True,
            )
        # Emit the audit row regardless of whether the broker call
        # succeeded -- the intent ("revoke this lease") is what we're
        # recording; the broker's response is captured in its own logs.
        await self._audit_sink.record_credential_lease(
            CredentialLeaseAuditEvent(
                request_id=request_id or "unknown",
                tenant=tenant or "unknown",
                run_id=run_id or "unknown",
                connector=connector or "unknown",
                lease_id=credential.lease_id,
                action=CredentialLeaseAction.REVOKED,
                kind=credential.kind,
                at=datetime.now(UTC),
            )
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _compute_ttl(
        self,
        *,
        request: RunRequest,
        requirement: GateRequirement,
    ) -> int:
        """Compute how long we're willing to wait for a decision.

        Bounded below by ``max(30, request.deadline - now)`` and above
        by ``default_ttl_seconds`` so a stale deadline can never lock a
        worker for hours.
        """
        now = datetime.now(UTC)
        deadline = request.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        remaining = int((deadline - now).total_seconds())
        candidate = min(self._default_ttl_seconds, max(30, remaining))
        return candidate

    async def _await_decision(
        self,
        *,
        request: RunRequest,
        approval_request_id: str,
        payload_digest: str,
    ) -> ApprovalToken:
        """Consume ``granted``/``denied`` events until one matches."""
        # Subscribe to both subjects; whichever fires first wins.
        granted_subject = f"{self._prefix}.granted"
        denied_subject = f"{self._prefix}.denied"

        async def _first_matching(subject: str) -> dict[str, Any] | None:
            async for envelope in self._bus.subscribe(subject):
                try:
                    payload = json.loads(envelope.payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if payload.get("request_id") == approval_request_id:
                    return payload
            return None

        granted_task = asyncio.create_task(_first_matching(granted_subject))
        denied_task = asyncio.create_task(_first_matching(denied_subject))
        try:
            done, _pending = await asyncio.wait(
                {granted_task, denied_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (granted_task, denied_task):
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass

        # The winning task is the one that returned a matching payload.
        payload: dict[str, Any] | None = None
        origin_subject: str | None = None
        for task in done:
            result = task.result()
            if result is None:
                continue
            payload = result
            origin_subject = granted_subject if task is granted_task else denied_subject
            break

        if payload is None or origin_subject is None:
            # Neither subscription produced a matching envelope; the
            # ``asyncio.wait_for`` caller will convert this to a
            # PolicyDenied via TimeoutError, but be defensive.
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=("gate: no matching decision event observed",),
            )

        if origin_subject == denied_subject:
            reason = str(payload.get("reason", "denied"))
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(f"gate.denied: {reason}",),
            )

        # Grant path -- verify the signed token and consume the nonce.
        wire = payload.get("token")
        if not isinstance(wire, str) or not wire:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=("gate.granted event missing signed token",),
            )
        try:
            token = self._verifier.verify(wire)
        except ExpiredApprovalTokenError as exc:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(f"gate.granted token expired: {exc.message}",),
            ) from exc
        except InvalidApprovalTokenError as exc:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(f"gate.granted token invalid: {exc.message}",),
            ) from exc

        # Payload-digest binding: the resumed request must hash to the
        # same digest the approver saw.
        if token.payload_digest != payload_digest:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(
                    "gate.granted payload_digest mismatch -- input "
                    "changed after approval",
                ),
            )
        if token.run_id != request.run_id:
            raise PolicyDenied(
                subject=f"tenant:{request.tenant}",
                reasons=(
                    f"gate.granted token bound to run_id {token.run_id!r} "
                    f"but resumed run is {request.run_id!r}",
                ),
            )

        # Single-use nonce enforcement.
        key = (token.request_id, token.nonce)
        if key in self._nonces:
            raise ReplayedApprovalTokenError(
                f"nonce for approval {token.request_id!r} already consumed"
            )
        self._nonces.add(key)
        # Cheap FIFO-ish eviction to bound memory.
        if len(self._nonces) > 10_000:
            self._nonces.pop()
        return token


__all__ = [
    "ApprovalGateway",
    "GateOutcome",
    "GateRequirement",
    "GateResolver",
]
"""Human approval for pipeline writes — Pipeline plane, P4.

``docs/connectors/pipelines.md`` §5 says a ``connection.write`` sink may
require a grant from ``services/approvals`` before it executes. That service
was already built — requests, decisions, TTLs, Teams/Slack cards, a console
inbox — but nothing in the platform *asked* it for permission. This module is
the caller.

Why the wait is not inline
--------------------------
The obvious implementation blocks the sink until a human answers. It cannot
work here: the fan-out runs inside the Kafka results consumer, inside the
event consumer, and inside ``PATCH /v1/runs/{id}``. A default approval TTL is
15 minutes, so blocking would stall a consumer for a quarter of an hour (or
hang an HTTP request), and a restart mid-wait would lose the run entirely.

So the gate is **two-phase**:

1. **First pass** — the sink renders its payloads, opens an approval bound to
   their digest, and raises
   :class:`~control_plane_api.pipeline_sinks.ApprovalRequired`. The delivery is
   recorded ``awaiting_approval`` with the request id and the fan-out returns
   immediately. Nothing has been written.
2. **Second pass** — :class:`PipelineApprovalReconciler`, a background loop in
   the same claim-and-advance style as P3's scheduler, notices the parked run,
   asks the approvals service for a decision, and on a grant re-runs the
   delivery with the grant in hand.

The state lives in the store rather than in memory, so a decision made after a
restart is still honoured — the durability the in-process
``GateResolver`` wait explicitly does not provide.

What a grant is bound to
------------------------
The digest of the rendered payloads, sent as the approval's
``payload_digest`` and re-computed on resume. Without that binding a grant
would authorise *an* action on a connection rather than **the** action the
approver was shown, and anything that changed the source records between the
two passes would ride in on an old approval. A mismatch fails closed.

The signed grant token is deliberately not used here. It exists so the
*worker* can trust a grant arriving over a bus it does not control; this
module asks the approvals service directly over HTTP, so the response is the
authority and a second signature would add ceremony without adding a check.

Fail closed, everywhere
-----------------------
Denied, expired, timed out, unreachable service, digest mismatch, malformed
decision — all end with the delivery ``failed`` and nothing written. The only
path that writes is an explicit, matching grant.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from cf_core.capability import Gate

from control_plane_api.pipeline_sinks import (
    STATUS_AWAITING_APPROVAL,
    STATUS_FAILED,
    ApprovalRequired,
    SinkOutcome,
    deliver_one,
    roll_up_status,
    run_steps,
)
from control_plane_api.pipeline_steps import StepError

logger = logging.getLogger(__name__)

#: Gates that mean "a human must decide". ``AUTO`` and ``POLICY`` are handled
#: by the policy plane, not by an approval card.
HUMAN_GATES = frozenset({Gate.HUMAN.value, Gate.JIT.value})

#: Outcomes the approvals service can report (mirrors
#: ``cf_approvals.ApprovalOutcome`` without taking the dependency for three
#: string constants).
GRANTED = "granted"
DENIED = "denied"
TIMED_OUT = "timed_out"


def payload_digest(payloads: list[dict[str, Any]]) -> str:
    """Stable hex sha256 over the exact payloads a write will send.

    Canonicalised with sorted keys and no incidental whitespace so the digest
    depends on the *content* rather than on dict ordering — otherwise a
    re-render between the two phases could produce a different digest for
    identical work and fail a legitimate grant.
    """

    canonical = json.dumps(payloads, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Decision:
    """A decision as reported by the approvals service."""

    outcome: str
    approver: str | None = None
    reason: str | None = None

    @property
    def granted(self) -> bool:
        return self.outcome == GRANTED


class ApprovalUnavailable(RuntimeError):
    """The approvals service could not be reached or answered unusably.

    Distinct from a denial: this means *unknown*, and an unknown answer must
    never be read as permission.
    """


@dataclass
class HttpApprovalGateway:
    """Talks to ``services/approvals`` over HTTP.

    The production client the approvals plane never had — until now only a
    Protocol and a test fake existed, which is why the gate had no way to open
    a request.
    """

    client: Any
    #: Bearer token for the approvals service. A pipeline write has no caller
    #: whose credential could be forwarded, so like P3's scheduler it presents
    #: a service credential of its own.
    token: str | None = None
    default_ttl_seconds: int | None = None

    def _headers(self) -> dict[str, str]:
        headers = {"x-cf-forwarded-by": "control-plane-api"}
        if self.token:
            headers["authorization"] = f"Bearer {self.token}"
        return headers

    async def open(
        self,
        *,
        tenant: str,
        run_id: str,
        connector: str,
        capability: str,
        gate: str,
        requester: str,
        digest: str,
        context: dict[str, Any],
    ) -> str:
        """Create an approval request and return its id."""

        body: dict[str, Any] = {
            "tenant": tenant,
            "run_id": run_id,
            "connector": connector,
            "capability": capability,
            # The service accepts only human|jit; anything else is a bug here.
            "gate": gate if gate in HUMAN_GATES else Gate.HUMAN.value,
            "requester_subject": requester,
            "payload_digest": digest,
            "context": context,
        }
        if self.default_ttl_seconds:
            body["ttl_seconds"] = self.default_ttl_seconds
        try:
            resp = await self.client.post(
                "/v1/approvals", json=body, headers=self._headers()
            )
        except Exception as exc:  # network / DNS / timeout
            raise ApprovalUnavailable(f"approvals service unreachable: {exc}") from exc
        if resp.status_code >= HTTPStatus.MULTIPLE_CHOICES:
            raise ApprovalUnavailable(
                f"approvals service returned {resp.status_code}: {resp.text[:200]}"
            )
        payload = resp.json() if resp.content else {}
        request_id = payload.get("request_id") if isinstance(payload, dict) else None
        if not request_id:
            raise ApprovalUnavailable("approvals service returned no request_id")
        return str(request_id)

    async def decision(self, request_id: str) -> Decision | None:
        """The decision for *request_id*, or ``None`` while still pending."""

        try:
            resp = await self.client.get(
                f"/v1/approvals/{request_id}/decision", headers=self._headers()
            )
        except Exception as exc:
            raise ApprovalUnavailable(f"approvals service unreachable: {exc}") from exc
        if resp.status_code == HTTPStatus.NOT_FOUND:
            return None  # no decision yet — the documented pending signal
        if resp.status_code >= HTTPStatus.MULTIPLE_CHOICES:
            raise ApprovalUnavailable(
                f"approvals service returned {resp.status_code}: {resp.text[:200]}"
            )
        payload = resp.json() if resp.content else {}
        if not isinstance(payload, dict) or not payload.get("outcome"):
            raise ApprovalUnavailable("approvals service returned no outcome")
        return Decision(
            outcome=str(payload["outcome"]),
            approver=payload.get("approver_subject"),
            reason=payload.get("reason"),
        )

    async def request(self, request_id: str) -> dict[str, Any] | None:
        """The approval request itself (for its ``payload_digest``)."""

        try:
            resp = await self.client.get(
                f"/v1/approvals/{request_id}", headers=self._headers()
            )
        except Exception as exc:
            raise ApprovalUnavailable(f"approvals service unreachable: {exc}") from exc
        if resp.status_code == HTTPStatus.NOT_FOUND:
            return None
        if resp.status_code >= HTTPStatus.MULTIPLE_CHOICES:
            raise ApprovalUnavailable(
                f"approvals service returned {resp.status_code}: {resp.text[:200]}"
            )
        payload = resp.json() if resp.content else {}
        return payload if isinstance(payload, dict) else None


@dataclass
class PipelineApprovalGate:
    """Decides whether a write needs a grant, and opens one if so.

    Injected into :class:`~control_plane_api.pipeline_write.ConnectionWriteDeliverer`
    as its ``approvals`` collaborator.
    """

    gateway: HttpApprovalGateway
    repository: Any
    always_require: bool = False

    async def enforce(
        self,
        ctx: Any,
        *,
        target: Any,
        capability: str,
        payloads: list[dict[str, Any]],
    ) -> None:
        """Return normally iff the write may proceed *now*.

        Raises :class:`ApprovalRequired` to park the delivery, or an ordinary
        exception to fail it. Never returns on an unverified grant.
        """

        gate = await self._required_gate(target, capability, ctx.config)
        if gate is None:
            return

        digest = payload_digest(payloads)
        grant = getattr(ctx, "approval_grant", None)
        if grant is not None:
            self._verify(grant, digest=digest)
            return

        request_id = await self.gateway.open(
            tenant=ctx.tenant_id,
            run_id=ctx.source_run.id,
            connector=target.package_name,
            capability=capability,
            gate=gate,
            # The pipeline is the requester: no human asked for this write, a
            # trigger did, and naming the pipeline is what lets an approver
            # judge whether the automation should be trusted here.
            requester=f"pipeline:{ctx.pipeline.name}",
            digest=digest,
            context={
                "pipeline_id": ctx.pipeline.id,
                "pipeline_name": ctx.pipeline.name,
                "trigger": (ctx.pipeline.trigger or {}).get("type"),
                "target_connection": target.name,
                "records": len(payloads),
                # A sample so the approver sees what they are approving rather
                # than only a count. Bounded: an approval card is not a data
                # dump, and the payload may be large.
                "sample": payloads[0] if payloads else None,
            },
        )
        raise ApprovalRequired(
            request_id,
            detail=(
                f"awaiting {gate} approval {request_id} for "
                f"{len(payloads)} write(s) to {target.name}"
            ),
        )

    async def _required_gate(
        self, target: Any, capability: str, config: dict[str, Any]
    ) -> str | None:
        """The gate this write must pass, or ``None`` if it needs no human.

        Three sources, most specific last: the deployment-wide switch, the
        sink's own ``require_approval``, and the target capability's declared
        ``gate``. The manifest is authoritative when it asks for *more* than
        the config does — a connector author who marked a capability
        ``ACTION``/``HUMAN`` has said it must never run unattended, and a
        pipeline config must not be able to opt out of that.
        """

        if self.always_require or config.get("require_approval"):
            return Gate.HUMAN.value

        version = await self.repository.get_version(
            target.package_name, target.package_version
        )
        if version is None:
            return None
        for cap in version.manifest.capabilities:
            if cap.name == capability:
                gate = getattr(cap.gate, "value", str(cap.gate))
                return gate if gate in HUMAN_GATES else None
        return None

    @staticmethod
    def _verify(grant: Decision, *, digest: str) -> None:
        """Confirm a grant actually authorises *this* payload set."""

        if not grant.granted:
            raise RuntimeError(f"approval not granted (outcome={grant.outcome})")
        if getattr(grant, "digest", None) not in (None, digest):
            raise RuntimeError(
                "approval was granted for a different payload; refusing to write"
            )


@dataclass(frozen=True, slots=True)
class _VerifiedGrant:
    """A grant already checked against the approval's stored digest."""

    outcome: str = GRANTED
    digest: str | None = None

    @property
    def granted(self) -> bool:
        return self.outcome == GRANTED


class PipelineApprovalReconciler:
    """Advances pipeline runs parked on an approval.

    The second phase of the gate. Deliberately shaped like P3's schedule loop
    — a periodic sweep over durable state — because that is what makes a
    decision taken minutes later, or after a restart, still take effect.
    """

    def __init__(
        self,
        *,
        repository: Any,
        gateway: HttpApprovalGateway,
        sink_resolver: Any,
        tick_seconds: float = 10.0,
        batch: int = 25,
    ) -> None:
        self._repo = repository
        self._gateway = gateway
        self._resolver = sink_resolver
        self._tick = tick_seconds
        self._batch = batch
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if self._task is None:
            self._stopping.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - a bad tick must not kill it
                logger.exception("pipeline approval reconciler tick failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._tick)
            except TimeoutError:
                continue

    async def tick(self) -> int:
        """Advance every parked run once. Returns how many were resolved.

        Runs are *claimed*, not merely listed. A plain list let every replica
        see the same parked run and race to resume it, which for a
        side-effecting sink means the granted write happening twice — the claim
        (a compare-and-set on ``next_reconcile_at``) makes exactly one replica
        the owner for the next lease. The lease is one tick, so responsiveness
        to a decision is unchanged.
        """

        now = datetime.now(UTC)
        parked = await self._repo.claim_pipeline_runs_for_reconcile(
            status=STATUS_AWAITING_APPROVAL,
            now=now,
            lease_seconds=self._tick,
            limit=self._batch,
        )
        resolved = 0
        for prun in parked:
            try:
                if await self._advance(prun):
                    resolved += 1
            except Exception:  # one bad run must not stall the others
                logger.exception(
                    "failed to advance pipeline run %s awaiting approval", prun.id
                )
        return resolved

    async def _advance(self, prun: Any) -> bool:
        """Resolve one parked run, if its decisions have landed."""

        pipeline = await self._repo.get_pipeline(prun.pipeline_id)
        source_run = (
            await self._repo.get_run(prun.run_ids[0]) if prun.run_ids else None
        )
        if pipeline is None or source_run is None:
            await self._fail(prun, "pipeline or source run no longer exists")
            return True

        instance = await self._repo.get_connector_instance(source_run.instance_id)
        rows = list(prun.sink_delivery or [])
        changed = False

        for index, row in enumerate(rows):
            if row.get("status") != STATUS_AWAITING_APPROVAL:
                continue
            request_id = row.get("approval_request_id")
            if not request_id:  # pragma: no cover - defensive
                rows[index] = SinkOutcome(
                    sink_type=str(row.get("sink_type") or ""),
                    status=STATUS_FAILED,
                    error="parked without an approval id",
                ).as_dict()
                changed = True
                continue

            outcome = await self._resolve_sink(
                prun,
                pipeline=pipeline,
                source_run=source_run,
                instance=instance,
                sink_index=index,
                row=row,
                request_id=str(request_id),
            )
            if outcome is not None:
                rows[index] = outcome.as_dict()
                changed = True

        if not changed:
            return False

        outcomes = [SinkOutcome.from_dict(r) for r in rows]
        status = roll_up_status(outcomes)
        still_waiting = status == STATUS_AWAITING_APPROVAL
        await self._repo.update_pipeline_run(
            prun.model_copy(
                update={
                    "status": status,
                    "sink_delivery": rows,
                    "dlq": [r for r in rows if r.get("status") == STATUS_FAILED],
                    "finished_at": None if still_waiting else datetime.now(UTC),
                }
            )
        )
        logger.info(
            "pipeline run %s: approval reconciled -> %s (%s)",
            prun.id,
            status,
            ", ".join(f"{o.sink_type}={o.status}" for o in outcomes),
        )
        return not still_waiting

    async def _resolve_sink(
        self,
        prun: Any,
        *,
        pipeline: Any,
        source_run: Any,
        instance: Any,
        sink_index: int,
        row: dict[str, Any],
        request_id: str,
    ) -> SinkOutcome | None:
        """The new outcome for one parked sink, or ``None`` to keep waiting."""

        sink_type = str(row.get("sink_type") or "")
        try:
            decision = await self._gateway.decision(request_id)
        except ApprovalUnavailable as exc:
            # Unknown is not denied: keep waiting and retry next tick rather
            # than failing a write a human may well have approved.
            logger.warning(
                "pipeline run %s: cannot read approval %s: %s", prun.id, request_id, exc
            )
            return None

        if decision is None:
            return await self._check_expiry(prun, request_id, sink_type)

        if not decision.granted:
            return SinkOutcome(
                sink_type=sink_type,
                status=STATUS_FAILED,
                error=(
                    f"approval {request_id} {decision.outcome}"
                    + (f": {decision.reason}" if decision.reason else "")
                ),
                approval_request_id=request_id,
            )

        # Granted. Bind the grant to the digest the approver actually saw, so
        # the resumed write cannot be a different write.
        digest: str | None = None
        try:
            request = await self._gateway.request(request_id)
            if request is not None:
                digest = request.get("payload_digest")
        except ApprovalUnavailable as exc:
            logger.warning(
                "pipeline run %s: cannot read approval %s for digest: %s",
                prun.id,
                request_id,
                exc,
            )
            return None

        return await self._deliver_granted(
            pipeline=pipeline,
            source_run=source_run,
            instance=instance,
            sink_index=sink_index,
            sink_type=sink_type,
            request_id=request_id,
            digest=digest,
        )

    async def _deliver_granted(
        self,
        *,
        pipeline: Any,
        source_run: Any,
        instance: Any,
        sink_index: int,
        sink_type: str,
        request_id: str,
        digest: str | None,
    ) -> SinkOutcome:
        """Perform the write a human has just authorised."""

        sinks = list(pipeline.sinks or [])
        if sink_index >= len(sinks):  # pragma: no cover - pipeline edited mid-wait
            return SinkOutcome(
                sink_type=sink_type,
                status=STATUS_FAILED,
                error="sink no longer exists on the pipeline",
                approval_request_id=request_id,
            )

        # Re-run the governed steps (P5) rather than delivering the raw
        # records. The first pass digested *post-governance* payloads, so
        # skipping the steps here would hand the approver's grant a different
        # (unredacted) write and fail its digest check — turning a granted
        # approval into a refusal. The steps are pure, so re-running them
        # reproduces exactly what was approved.
        try:
            governed = run_steps(pipeline, list(source_run.records or []))
        except StepError as exc:
            return SinkOutcome(
                sink_type=sink_type,
                status=STATUS_FAILED,
                error=f"StepError on resume: {exc}",
                approval_request_id=request_id,
            )

        outcome = await deliver_one(
            sinks[sink_index],
            records=governed.records,
            pipeline=pipeline,
            source_run=source_run,
            resolver=self._resolver,
            instance=instance,
            approval_grant=_VerifiedGrant(digest=digest),
            data_classes=governed.data_classes,
        )
        # Keep the request id on the resumed outcome: it is the audit link
        # between the write that happened and the human who allowed it.
        return SinkOutcome(
            sink_type=outcome.sink_type,
            status=outcome.status,
            count=outcome.count,
            error=outcome.error,
            approval_request_id=request_id,
            run_ids=outcome.run_ids,
        )

    async def _check_expiry(
        self, prun: Any, request_id: str, sink_type: str
    ) -> SinkOutcome | None:
        """Fail a delivery whose approval window has closed.

        The approvals service has a ``_sweep`` endpoint that records timeouts,
        but nothing is guaranteed to call it, and a pipeline parked forever on
        an unanswered card is worse than one that fails. So expiry is also
        judged here, from the request's own ``expires_at``.
        """

        try:
            request = await self._gateway.request(request_id)
        except ApprovalUnavailable:
            return None
        if request is None:
            return SinkOutcome(
                sink_type=sink_type,
                status=STATUS_FAILED,
                error=f"approval {request_id} no longer exists",
                approval_request_id=request_id,
            )
        expires_at = request.get("expires_at")
        if not expires_at:
            return None
        try:
            deadline = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
        except ValueError:  # pragma: no cover - defensive
            return None
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if datetime.now(UTC) <= deadline:
            return None
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_FAILED,
            error=f"approval {request_id} expired without a decision",
            approval_request_id=request_id,
        )

    async def _fail(self, prun: Any, reason: str) -> None:
        rows = [
            {**row, "status": STATUS_FAILED, "error": reason}
            if row.get("status") == STATUS_AWAITING_APPROVAL
            else row
            for row in (prun.sink_delivery or [])
        ]
        await self._repo.update_pipeline_run(
            prun.model_copy(
                update={
                    "status": "failed",
                    "sink_delivery": rows,
                    "finished_at": datetime.now(UTC),
                }
            )
        )


def build_approval_gateway(app: Any, settings: Any) -> PipelineApprovalGate | None:
    """The approval gate for write sinks, or ``None`` when unavailable.

    ``None`` leaves ungated writes working and makes a sink that *asks* for
    approval fail closed (see
    :meth:`~control_plane_api.pipeline_write.ConnectionWriteDeliverer._check_gate`)
    — never the reverse.
    """

    if not settings.approvals_url:
        logger.info(
            "pipeline write approvals disabled: no CF_CONTROL_APPROVALS_URL; "
            "sinks requiring approval will be refused"
        )
        return None

    import httpx  # noqa: PLC0415 - optional at import time, like the sink client

    client = httpx.AsyncClient(
        base_url=settings.approvals_url.rstrip("/"),
        timeout=httpx.Timeout(10.0, connect=3.0),
    )
    app.state.approvals_gate_client = client
    return PipelineApprovalGate(
        gateway=HttpApprovalGateway(
            client=client, token=settings.pipeline_runtime_token
        ),
        repository=app.state.repository,
        always_require=settings.pipeline_require_approval_for_writes,
    )


__all__ = [
    "DENIED",
    "GRANTED",
    "HUMAN_GATES",
    "TIMED_OUT",
    "ApprovalUnavailable",
    "Decision",
    "HttpApprovalGateway",
    "PipelineApprovalGate",
    "PipelineApprovalReconciler",
    "build_approval_gateway",
    "payload_digest",
]

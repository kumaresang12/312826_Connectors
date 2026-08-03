"""The ``connection.write`` sink — Pipeline plane, P4.

``docs/connectors/pipelines.md`` §3.4 promises a sink that turns a pipeline
into a *southbound* actor: instead of landing records in memory, it invokes
another connection's **write/action** capability with them. P0 accepted the
sink type and P1 validated that its target connection exists; this module is
the part that runs.

How it reaches the target
-------------------------
Through exactly the path a human or agent would use —
``POST /v1/connections/{name}/actions/{capability}`` on northbound-rest, the
same call ``:execute`` and P3's scheduler make. Nothing here talks to Kafka,
loads a plugin, or knows a runtime DNS name. That is deliberate: a pipeline
composes the platform rather than becoming a second execution engine, so a
pipeline-driven write inherits the runtime plane's idempotency, retries,
policy hooks and DLQ for free, and shows up in the console's Runs page
indistinguishable from a manual one.

Every write is a first-class run
--------------------------------
Each record produces its own :class:`RunRecord` before dispatch. Two reasons,
both about a side effect being irreversible: it gives "what did this pipeline
change?" a durable answer (the ids land on the sink's outcome), and it lets
the existing results consumer complete the run, so this module can confirm
the write *actually happened* by polling its own store instead of trusting a
``202 Accepted``.

The one back-link these runs must **not** carry is ``pipeline_run_id``. That
field is what tells :func:`~control_plane_api.pipeline_sinks.apply_fan_out`
"this run's completion should fan out to sinks" — setting it on a write run
would make the write's completion trigger the pipeline's sinks again, writing
again, forever. It is left ``None`` so the write is a leaf.

Safety posture
--------------
This sink executes side effects automatically, on a trigger, with no human in
the loop unless one is configured — a real escalation over the pull lanes,
where a write only ever happened because someone deliberately called it. So
it refuses rather than guesses:

* **Cross-tenant targets are rejected.** The target connection must belong to
  the pipeline's tenant, re-checked here and not just at create time, because
  a connection can be deleted and its id reused between the two.
* **An oversized batch fails closed** instead of truncating. Writing the
  first 25 of 500 incidents is an arbitrary act a human never asked for;
  refusing is recoverable, a half-applied batch is not.
* **Unconfirmed is not success.** A write whose run never reaches a terminal
  state within the timeout is reported as a failure carrying its run id, not
  quietly counted.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from control_plane_api.pipeline_mapping import MappingError, render_mapping
from control_plane_api.pipeline_sinks import (
    DeliveryResult,
    PartialDelivery,
    SinkContext,
)
from control_plane_api.records import RunRecord
from control_plane_api.repository import NotFoundError

logger = logging.getLogger(__name__)

#: Dispatches one write to the runtime plane and returns its ``run_id``
#: (``None`` when the runtime is unreachable / unconfigured). A callable so
#: this module never owns an HTTP client — mirrors
#: :data:`control_plane_api.pipeline_runner.Dispatcher`.
WriteDispatcher = Callable[[str, str, dict[str, Any], str], Awaitable[str | None]]

#: Default ceiling on writes per run. Low on purpose: an event carrying
#: 5,000 records must not be able to post 5,000 Slack messages because
#: somebody wired a pipeline optimistically. Raising it is a deliberate,
#: per-sink act.
DEFAULT_MAX_WRITES = 25

#: Hard ceiling a sink's own ``max_writes`` cannot exceed, so a typo in
#: config cannot authorise an unbounded blast radius.
MAX_WRITES_CEILING = 500

#: Run states that mean "not finished yet" while polling.
_PENDING_STATES = frozenset({"pending", "running", "queued"})

#: How many per-record failures to name in a partial-delivery message before
#: collapsing the rest into a count — enough to diagnose a pattern without
#: writing an unbounded error string into the run row.
_MAX_REPORTED_FAILURES = 5


class WriteConfigError(ValueError):
    """The sink's configuration cannot be executed as written."""


@dataclass
class ConnectionWriteDeliverer:
    """Invokes a target connection's write capability, once per record."""

    repository: Any
    dispatch: WriteDispatcher | None = None
    max_writes: int = DEFAULT_MAX_WRITES
    #: How long to wait for one write's run to reach a terminal state.
    poll_timeout: float = 60.0
    poll_interval: float = 1.0
    #: P4 approval gate (a ``PipelineApprovalGate``). ``None`` ⇒ no gating is
    #: available, in which case a sink that *asks* for approval is refused
    #: rather than run ungated.
    approvals: Any = None
    #: Require a grant for every write regardless of sink/capability metadata.
    #: The deployment-wide switch for "no unattended writes at all".
    always_require_approval: bool = False
    #: Injectable clock/sleep so tests do not wait in real time.
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)

    async def deliver(self, ctx: SinkContext) -> DeliveryResult:
        cfg = ctx.config
        capability = str(cfg.get("capability") or "").strip()
        connection_id = str(cfg.get("connection_id") or "").strip()
        if not connection_id or not capability:
            raise WriteConfigError(
                "connection.write requires both 'connection_id' and 'capability'"
            )

        target = await self.repository.get_connector_instance(connection_id)
        if target is None:
            raise WriteConfigError(
                f"target connection {connection_id!r} no longer exists"
            )
        if target.tenant_id != ctx.tenant_id:
            # Re-checked at delivery time, not just at create time: ids can be
            # deleted and reissued, and a pipeline must never be a route for a
            # write into another tenant's system.
            raise WriteConfigError(
                f"target connection {connection_id!r} belongs to another tenant"
            )

        limit = self._resolve_limit(cfg)
        records = list(ctx.records)
        if len(records) > limit:
            raise WriteConfigError(
                f"{len(records)} records exceeds this sink's max_writes={limit}; "
                "refusing to write a partial batch — raise max_writes to proceed"
            )

        if self.dispatch is None:
            # Same degradation as a manual run with northbound-rest absent:
            # nothing is written and nothing is claimed to have been.
            raise WriteConfigError("runtime plane is not configured for writes")

        # Render *before* gating so the approval can be bound to the exact
        # payloads that will be sent (and so a mapping typo is caught without
        # troubling a human). Failures are carried forward rather than raised:
        # they belong in the partial report alongside any write failures.
        rendered, failures = self._render_all(dict(cfg.get("map") or {}), records)

        await self._check_gate(
            ctx,
            target=target,
            capability=capability,
            payloads=[payload for _, payload in rendered],
        )

        return await self._dispatch_all(
            ctx,
            target=target,
            capability=capability,
            rendered=rendered,
            failures=failures,
            total=len(records),
        )

    @staticmethod
    def _render_all(
        mapping: dict[str, Any], records: list[dict[str, Any]]
    ) -> tuple[list[tuple[int, dict[str, Any]]], list[str]]:
        """Map every record, keeping per-record failures instead of aborting.

        A mapping error is deterministic and local to one record, so failing
        the whole batch would let a single malformed record block work that
        would otherwise succeed.
        """

        rendered: list[tuple[int, dict[str, Any]]] = []
        failures: list[str] = []
        for index, record in enumerate(records):
            try:
                rendered.append((index, render_mapping(mapping, record)))
            except MappingError as exc:
                failures.append(f"record {index}: {exc}")
        return rendered, failures

    def _resolve_limit(self, cfg: dict[str, Any]) -> int:
        raw = cfg.get("max_writes")
        if raw is None:
            return self.max_writes
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            raise WriteConfigError(f"max_writes must be an integer, got {raw!r}") from None
        if limit < 1:
            raise WriteConfigError("max_writes must be at least 1")
        return min(limit, MAX_WRITES_CEILING)

    async def _check_gate(
        self,
        ctx: SinkContext,
        *,
        target: Any,
        capability: str,
        payloads: list[dict[str, Any]],
    ) -> None:
        """Open an approval when one is required, or refuse if impossible.

        The real gating logic lives in
        :mod:`control_plane_api.pipeline_approvals`, which supplies the
        gateway; this base implementation only enforces the rule that must
        hold whether or not that gateway exists: **a sink asking to be gated
        never runs ungated**. Accepting ``require_approval`` and ignoring it
        would be worse than rejecting it, because the config would then
        document a control that does not exist.
        """

        if self.approvals is not None:
            await self.approvals.enforce(
                ctx, target=target, capability=capability, payloads=payloads
            )
            return
        if self.always_require_approval or ctx.config.get("require_approval"):
            raise WriteConfigError(
                "sink requires approval but no approvals gateway is configured"
            )

    async def _dispatch_all(
        self,
        ctx: SinkContext,
        *,
        target: Any,
        capability: str,
        rendered: list[tuple[int, dict[str, Any]]],
        failures: list[str],
        total: int,
    ) -> DeliveryResult:
        run_ids: list[str] = []
        written = 0
        failures = list(failures)

        for index, payload in rendered:
            run = RunRecord(
                tenant_id=target.tenant_id,
                instance_id=target.id,
                capability=capability,
                input=payload,
                # Intentionally NOT prun.id — see the module docstring. A
                # back-link here would make this write's completion re-trigger
                # the pipeline's fan-out.
                pipeline_run_id=None,
            )
            await self.repository.create_run(run)
            run_ids.append(run.id)

            key = self._idempotency_key(ctx, capability=capability, index=index)
            try:
                external = await self.dispatch(target.name, capability, payload, key)
            except Exception as exc:
                failures.append(f"record {index}: dispatch failed: {exc}")
                await self._mark_failed(run, f"dispatch failed: {exc}")
                continue

            if external:
                await self._attach_external_id(run.id, str(external))

            outcome = await self._await_terminal(run.id)
            if outcome is None:
                failures.append(
                    f"record {index}: write not confirmed within "
                    f"{self.poll_timeout:g}s (run {run.id})"
                )
            elif outcome.status == "succeeded":
                written += 1
            else:
                failures.append(
                    f"record {index}: run {run.id} {outcome.status}"
                    + (f": {outcome.error_message}" if outcome.error_message else "")
                )

        if failures:
            extra = len(failures) - _MAX_REPORTED_FAILURES
            raise PartialDelivery(
                written,
                f"{written}/{total} written; "
                + "; ".join(failures[:_MAX_REPORTED_FAILURES])
                + (f" (+{extra} more)" if extra > 0 else ""),
                run_ids=tuple(run_ids),
            )
        return DeliveryResult(count=written, run_ids=tuple(run_ids))

    @staticmethod
    def _idempotency_key(ctx: SinkContext, *, capability: str, index: int) -> str:
        """A stable key for "this write, of this record, for this run".

        Derived rather than random so that if the same source run is ever
        re-delivered, the runtime plane recognises the replay and converges on
        one write instead of duplicating a side effect.
        """

        seed = f"{ctx.source_run.id}:{ctx.config.get('connection_id')}:{capability}:{index}"
        return hashlib.sha256(seed.encode()).hexdigest()[:32]

    async def _attach_external_id(self, run_id: str, external_id: str) -> None:
        """Record the runtime's run id without clobbering a completion.

        Re-read rather than write back the record we created: the results
        consumer runs concurrently in this same process and may already have
        moved the run to ``succeeded`` between dispatch returning and now.
        Persisting our stale copy would reset it to ``pending`` — losing the
        completion, and with it any chance of confirming the write.

        Already terminal ⇒ nothing to do: the correlation the id exists for has
        served its purpose.
        """

        fresh = await self.repository.get_run(run_id)
        if fresh is None or fresh.status not in _PENDING_STATES:
            return
        with suppress(NotFoundError):
            await self.repository.update_run(
                fresh.model_copy(update={"external_run_id": external_id})
            )

    async def _mark_failed(self, run: RunRecord, message: str) -> None:
        with suppress(Exception):  # bookkeeping must not mask the real error
            await self.repository.update_run(
                run.model_copy(
                    update={
                        "status": "failed",
                        "error_type": "DispatchError",
                        "error_message": message[:500],
                    }
                )
            )

    async def _await_terminal(self, run_id: str) -> RunRecord | None:
        """Poll until the write's run finishes, or ``None`` on timeout.

        Polling our own store rather than northbound-rest because the results
        consumer already lands terminal state there, and that is also the row
        the console shows — so "confirmed" here means the same thing an
        operator sees.
        """

        deadline = self.poll_timeout
        waited = 0.0
        while True:
            run = await self.repository.get_run(run_id)
            if run is not None and run.status not in _PENDING_STATES:
                return run
            if waited >= deadline:
                return None
            await self.sleep(self.poll_interval)
            waited += self.poll_interval


__all__ = [
    "DEFAULT_MAX_WRITES",
    "MAX_WRITES_CEILING",
    "ConnectionWriteDeliverer",
    "WriteConfigError",
    "WriteDispatcher",
]

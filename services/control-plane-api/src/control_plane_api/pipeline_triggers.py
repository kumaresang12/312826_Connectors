"""The two automatic pipeline triggers: schedule and event (P3).

``docs/connectors/pipelines.md`` §3.1 gives a pipeline three triggers. Manual
is an HTTP route; the other two are background runtimes and live here. Both
end in the same call — :func:`pipeline_runner.start_pipeline_run` — so what
differs between a scheduled and an event-driven pipeline is only *when* it
fires and *where its records come from*, never how it is recorded.

Both live in ``control-plane-api`` rather than a new service because the
pipeline store is here: a sidecar would need an API to ask "what is due?" and
"which pipelines match this event?", which is a lot of surface to maintain for
a loop and a consumer. They follow the ``RunResultsConsumer`` precedent of a
background task owned by the app lifespan, and both degrade to a no-op when
unconfigured so offline dev and the test-suite are unaffected.

Why not the existing machinery
------------------------------
``services/scheduler`` is a *rate-limited dispatch gateway* (token bucket →
``cf.runs.*``), not a cron engine — it has no notion of time-based firing, so
there was nothing to hook into. Temporal Schedules do fire on time, but only
interval-based and only in the ingestion worker; adopting them here would put
a Temporal client dependency in the control plane to gain durability we get
from :meth:`Repository.claim_due_pipelines` instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from control_plane_api.pipeline_runner import effective_capability, start_pipeline_run
from control_plane_api.records import PipelineRecord
from control_plane_api.repository import DuplicateError, Repository

logger = logging.getLogger(__name__)


def _schedule_trigger_key(pipeline: PipelineRecord) -> str | None:
    """The dedupe identity of the schedule tick this pipeline owes.

    The consumed due-time, which is what makes two attempts at *the same* tick
    collide while consecutive ticks stay distinct. ``None`` when nothing is
    stamped, which is how a caller outside the claim path (a test firing
    directly) keeps the old unconstrained behaviour.
    """

    if pipeline.pending_tick_at is None:
        return None
    return f"schedule:{pipeline.pending_tick_at.isoformat()}"

#: How often the schedule loop asks the store for due pipelines. The floor on
#: interval schedules is 10s (``pipeline_schedule.MIN_INTERVAL_SECONDS``), so
#: ticking faster than that only adds queries; the claim advances the due-time
#: from *now*, so a tick landing late delays a run but never loses it.
DEFAULT_TICK_SECONDS = 5.0

#: How long a claimed-but-unstarted tick must sit before it is re-fired. Only a
#: process death leaves one set — every path through ``_fire`` clears it — so
#: this only needs to exceed the gap between the claim and the run insert, which
#: is two statements. Kept at a minute anyway so a paused debugger or a slow
#: dispatch cannot provoke a recovery that races the original.
DEFAULT_ABANDON_AFTER_SECONDS = 60.0


class PipelineScheduleTrigger:
    """Fires pipelines whose ``schedule`` has come due.

    Owns no schedule state of its own: every tick asks the repository to
    *claim* what is due (see :meth:`Repository.claim_due_pipelines`), which
    both returns the work and advances the next due-time atomically. Keeping
    the atomicity in the store is what lets more than one control-plane
    replica run this loop without double-firing.
    """

    def __init__(
        self,
        *,
        repository: Repository,
        dispatcher: (
            Callable[[PipelineRecord, Any, Any], Awaitable[str | None]] | None
        ) = None,
        sink_resolver: Any = None,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        batch_limit: int = 50,
        abandon_after_seconds: float = DEFAULT_ABANDON_AFTER_SECONDS,
    ) -> None:
        self._repo = repository
        self._dispatcher = dispatcher
        self._sinks = sink_resolver
        self._tick = tick_seconds
        self._limit = batch_limit
        self._abandon_after = abandon_after_seconds
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None:  # pragma: no cover - defensive
            return
        self._task = asyncio.create_task(self._run_forever())
        logger.info("pipeline schedule trigger started (tick=%.1fs)", self._tick)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run_forever(self) -> None:  # pragma: no cover - timing loop
        while True:
            try:
                await asyncio.sleep(self._tick)
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                # A failing tick must not kill the loop: the next one re-reads
                # the store, and the claim has already moved the due-time on.
                logger.exception("pipeline schedule tick failed")

    async def tick(self, *, now: datetime | None = None) -> list[str]:
        """Claim and fire everything due. Returns the pipeline-run ids started.

        Public and separate from the loop so tests drive it directly with an
        explicit ``now`` instead of sleeping.

        Recovery comes first: a tick claimed by a process that then died is owed
        a run, and firing it late is better than losing it. The claim itself
        cannot recover that, because advancing ``next_run_at`` is what erases the
        evidence — see :attr:`PipelineRecord.pending_tick_at`.
        """

        moment = now or datetime.now(UTC)
        started = await self._refire_abandoned(now=moment)
        due = await self._repo.claim_due_pipelines(now=moment, limit=self._limit)
        for pipeline in due:
            prun_id = await self._fire(pipeline)
            if prun_id is not None:
                started.append(prun_id)
        return started

    async def _refire_abandoned(self, *, now: datetime) -> list[str]:
        """Re-fire ticks that were claimed but never became a run.

        Safe to attempt more than once, and safe for two replicas to attempt at
        the same time, because the run carries the tick's own due-time as its
        ``trigger_key``: whoever loses the insert gets a duplicate and stops.
        That is why this needs no lease of its own.
        """

        cutoff = now - timedelta(seconds=self._abandon_after)
        abandoned = await self._repo.list_pipelines_with_abandoned_tick(
            before=cutoff, limit=self._limit
        )
        started: list[str] = []
        for pipeline in abandoned:
            logger.warning(
                "pipeline %s (%s): schedule tick %s was claimed but never ran; "
                "re-firing",
                pipeline.name,
                pipeline.id,
                pipeline.pending_tick_at,
            )
            prun_id = await self._fire(pipeline)
            if prun_id is not None:
                started.append(prun_id)
        return started

    async def _fire(self, pipeline: PipelineRecord) -> str | None:
        """Start one scheduled run. Never raises — one bad pipeline is not fatal.

        Always clears the pipeline's ``pending_tick_at``, whatever the outcome.
        The stamp exists to catch a firing that was *interrupted*, so anything
        this method reaches a conclusion about — started, skipped for a missing
        connection, or failed outright — is accounted for and must not be
        re-fired. Only a process death leaves it set.
        """

        try:
            inst = await self._repo.get_connector_instance(
                str(pipeline.source.get("connection_id") or "")
            )
            if inst is None or inst.tenant_id != pipeline.tenant_id:
                logger.warning(
                    "pipeline %s (%s): source connection missing, skipping run",
                    pipeline.name,
                    pipeline.id,
                )
                return None
            capability = effective_capability(pipeline.source, inst)
            if capability is None:
                logger.warning(
                    "pipeline %s (%s): no capability and no connection default",
                    pipeline.name,
                    pipeline.id,
                )
                return None

            async def _dispatch(run: Any) -> str | None:
                if self._dispatcher is None:
                    return None
                return await self._dispatcher(pipeline, inst, run)

            prun = await start_pipeline_run(
                self._repo,
                pipeline,
                instance=inst,
                capability=capability,
                trigger_type="schedule",
                dispatch=_dispatch,
                sink_resolver=self._sinks,
                # The tick's own due-time, so a re-fire of this tick collides
                # with the run it already produced instead of doubling it.
                trigger_key=_schedule_trigger_key(pipeline),
            )
            logger.info(
                "pipeline %s fired on schedule (pipeline_run=%s)",
                pipeline.name,
                prun.id,
            )
            return prun.id
        except DuplicateError:
            # This tick already produced a run — a re-fire that raced the
            # original, or the replica that recovered it first.
            logger.info(
                "pipeline %s (%s): schedule tick %s already ran, skipping",
                pipeline.name,
                pipeline.id,
                pipeline.pending_tick_at,
            )
            return None
        except Exception:
            logger.exception(
                "pipeline %s (%s): scheduled run failed to start",
                pipeline.name,
                pipeline.id,
            )
            return None
        finally:
            await self._clear_tick(pipeline)

    async def _clear_tick(self, pipeline: PipelineRecord) -> None:
        """Mark this pipeline's claimed tick as accounted for."""

        if pipeline.pending_tick_at is None:
            return
        try:
            await self._repo.clear_pending_tick(pipeline.id)
        except Exception:  # pragma: no cover - best-effort bookkeeping
            # Left set, so the next sweep re-fires — and the trigger key makes
            # that harmless if the run did start.
            logger.warning(
                "pipeline %s (%s): could not clear its pending tick",
                pipeline.name,
                pipeline.id,
                exc_info=True,
            )


# ---------------------------------------------------------------------------
# Event trigger
# ---------------------------------------------------------------------------


def records_from_envelope(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The records an inbound event carries.

    Two envelope shapes reach ``cf.events.*`` and a pipeline may legitimately
    be driven by either:

    * a **run outcome** republished by ``northbound-events``' results bridge,
      which nests a list under ``payload["records"]``; and
    * an **inbound vendor event** from ``southbound-events``, whose payload
      *is* the record (a ServiceNow row, say) with no wrapper.

    Treating the second as "no records" would silently drop exactly the
    system-to-system case event triggers exist for, so a payload with no
    ``records`` key is taken as a single record.
    """

    raw = payload.get("records")
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    # A bare status envelope carries no business data — don't invent a record.
    if not payload or set(payload) <= {"status", "run_id", "attempts"}:
        return []
    return [payload]


def envelope_trigger_key(envelope: Any) -> str | None:
    """The dedupe identity of an inbound event.

    ``cf.events.*`` is at-least-once and the bus commits *after* the handler, so
    a process that dies between fanning out and committing sees the same envelope
    again on restart — and without an identity that becomes a second pipeline run
    delivering the same records a second time.

    Prefers the producer's explicit ``idempotency_key`` (its own statement about
    what this event *is*, which survives a re-publish under a new envelope id)
    and falls back to the envelope ``id``, which every envelope has. ``None``
    only when neither exists, where the honest choice is to run rather than to
    drop the event on a guess about its identity.
    """

    for attr in ("idempotency_key", "id"):
        value = getattr(envelope, attr, None)
        if value:
            return f"event:{value}"
    return None


def matches(pipeline: PipelineRecord, *, connector: str, capability: str) -> bool:
    """Whether an event for ``connector``/``capability`` should fire *pipeline*.

    Mirrors ``northbound_webhooks.models.Subscription.matches``: an absent
    field in the trigger's matcher is a wildcard, so ``{}`` means "any event
    for my tenant". Tenant is matched by the caller, which knows the envelope.
    """

    if pipeline.state != "active":
        return False
    if str(pipeline.trigger.get("type") or "") != "event":
        return False
    matcher = pipeline.trigger.get("event") or {}
    if not isinstance(matcher, dict):
        return False
    want_connector = matcher.get("connector")
    if want_connector and want_connector != connector:
        return False
    want_capability = matcher.get("capability")
    return not (want_capability and want_capability != capability)


class PipelineEventTrigger:
    """Fires pipelines whose event matcher accepts an inbound envelope.

    Consumes ``cf.events.*`` by **regex pattern**, copying the proven
    ``northbound-webhooks`` delivery consumer rather than the control plane's
    own results consumer: the results consumer subscribes to an explicit topic
    list built from a configured connector list, which cannot see a topic for
    a tenant that did not exist at boot. Event topics are per tenant
    (``cf.events.{tenant}.{connector}``), so pattern subscription is the only
    option that picks up a new tenant without a restart.
    """

    def __init__(
        self,
        *,
        repository: Repository,
        bootstrap_servers: str,
        group_id: str = "cf-control-pipeline-events",
        sink_resolver: Any = None,
        subscribe: Callable[[], AsyncIterator[Any]] | None = None,
    ) -> None:
        self._repo = repository
        self._bootstrap = bootstrap_servers
        self._group = group_id
        self._sinks = sink_resolver
        #: Injectable so tests feed envelopes without a broker.
        self._subscribe = subscribe
        self._task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._bootstrap) or self._subscribe is not None

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._task = asyncio.create_task(self._run_forever())
        logger.info("pipeline event trigger started (group=%s)", self._group)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def _stream(self) -> AsyncIterator[Any]:
        if self._subscribe is not None:
            return self._subscribe()
        from northbound_events.bus import AiokafkaEventBus  # noqa: PLC0415

        bus = AiokafkaEventBus(bootstrap_servers=self._bootstrap)
        return bus.subscribe_all(group=self._group)

    async def _run_forever(self) -> None:  # pragma: no cover - broker loop
        backoff = 1.0
        while True:
            try:
                async for envelope in self._stream():
                    await self.handle(envelope)
                    backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "pipeline event consumer failed; retrying in %.0fs", backoff
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def handle(self, envelope: Any) -> list[str]:
        """Fire every pipeline matching *envelope*. Returns pipeline-run ids.

        One envelope may fire several pipelines — that is the fan-in half of
        the plane, and each gets its own PipelineRun so their outcomes stay
        independent.
        """

        tenant_id = str(getattr(envelope, "tenant_id", "") or "")
        connector = str(getattr(envelope, "connector", "") or "")
        capability = str(getattr(envelope, "capability", "") or "")
        if not tenant_id:
            return []

        candidates = await self._repo.list_pipelines(
            tenant_id=tenant_id, state="active"
        )
        payload = dict(getattr(envelope, "payload", {}) or {})
        records = records_from_envelope(payload)
        trigger_key = envelope_trigger_key(envelope)
        started: list[str] = []
        for pipeline in candidates:
            if not matches(pipeline, connector=connector, capability=capability):
                continue
            prun_id = await self._fire(
                pipeline, records, capability or "event", trigger_key=trigger_key
            )
            if prun_id is not None:
                started.append(prun_id)
        return started

    async def _fire(
        self,
        pipeline: PipelineRecord,
        records: list[dict[str, Any]],
        capability: str,
        *,
        trigger_key: str | None = None,
    ) -> str | None:
        try:
            inst = await self._repo.get_connector_instance(
                str(pipeline.source.get("connection_id") or "")
            )
            if inst is None or inst.tenant_id != pipeline.tenant_id:
                logger.warning(
                    "pipeline %s (%s): source connection missing, skipping event",
                    pipeline.name,
                    pipeline.id,
                )
                return None
            prun = await start_pipeline_run(
                self._repo,
                pipeline,
                instance=inst,
                capability=effective_capability(pipeline.source, inst) or capability,
                trigger_type="event",
                # The event *is* the source (pipelines.md §3.2) — so hand the
                # records straight in and let the runner skip the source
                # dispatch and fan out now.
                inline_records=records,
                sink_resolver=self._sinks,
                trigger_key=trigger_key,
            )
            logger.info(
                "pipeline %s fired on event (pipeline_run=%s, records=%d)",
                pipeline.name,
                prun.id,
                len(records),
            )
            return prun.id
        except DuplicateError:
            # A redelivery of an envelope this pipeline already ran. Expected
            # under at-least-once, and a success: the records were delivered on
            # the first pass, so re-running would double every sink's side
            # effects. Info, not warning — nothing is wrong.
            logger.info(
                "pipeline %s (%s): event %s already handled, skipping",
                pipeline.name,
                pipeline.id,
                trigger_key,
            )
            return None
        except Exception:
            logger.exception(
                "pipeline %s (%s): event-driven run failed to start",
                pipeline.name,
                pipeline.id,
            )
            return None


__all__ = [
    "DEFAULT_ABANDON_AFTER_SECONDS",
    "DEFAULT_TICK_SECONDS",
    "PipelineEventTrigger",
    "PipelineScheduleTrigger",
    "envelope_trigger_key",
    "matches",
    "records_from_envelope",
]

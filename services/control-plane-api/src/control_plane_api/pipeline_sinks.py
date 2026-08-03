"""Per-pipeline sink resolution and fan-out — Pipeline plane, P2.

P1 persisted a pipeline's declared sinks and recorded every delivery as
``pending``. P2 makes them *execute*: when a pipeline's source run
completes, the records it produced are resolved against the pipeline's own
sink list and delivered to each one, and the per-sink outcome is written
back onto the :class:`~control_plane_api.records.PipelineRunRecord`.

Why this module is transport-free
---------------------------------
``docs/connectors/pipelines.md`` §4 is explicit that a pipeline
*composes* existing services rather than becoming a second execution
engine. So the fan-out engine here owns only the things that are genuinely
new — **which** sink a pipeline step refers to, **isolation** between
sinks, and how outcomes **roll up** into a run status — while each concrete
transport lives behind the :class:`SinkDeliverer` protocol and is
implemented in :mod:`control_plane_api.pipeline_deliverers`.

That split is what makes the interesting behaviour testable without a
broker, a Vault, or any satellite service: a fake deliverer is three lines.
It mirrors how :class:`~control_plane_api.run_results_consumer.RunResultsConsumer`
splits ``apply_result`` out of its Kafka plumbing for the same reason.

Failure model
-------------
Sinks are **independent**: one sink failing must not stop its siblings, or
a flaky webhook would silently cost the tenant its memory write. So every
delivery is isolated and the run reports a *per-sink* outcome:

* ``ok``      — delivered; ``count`` records accepted.
* ``skipped`` — nothing to do, or the sink type has no runtime yet (a
  ``planned`` registry entry). Deliberately not a failure: retrying would
  never change the outcome, exactly like the ingestion sink's
  ``200 ignored``.
* ``failed``  — the deliverer raised. Recorded with the error and added to
  the run's ``dlq`` list so it stays visible until a human looks.

A run rolls up to ``succeeded`` only when no sink failed; any failure makes
it ``failed`` while *keeping* the successful deliveries recorded, because
"memory write landed, Slack push didn't" is the useful thing to know and a
single overall status would erase it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from control_plane_api.pipeline_steps import Governance, StepError, apply_steps
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PipelineRecord,
    RunRecord,
)

logger = logging.getLogger(__name__)

#: Per-sink delivery states (see the module docstring's failure model).
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
#: P4: the sink needs a human grant before it may run. Not terminal — the
#: reconciler (:mod:`control_plane_api.pipeline_approvals`) resumes it.
STATUS_AWAITING_APPROVAL = "awaiting_approval"

#: States a delivery can still move out of. Everything else is final.
NON_TERMINAL_STATUSES = frozenset({STATUS_AWAITING_APPROVAL})


class ApprovalRequired(Exception):
    """Raised by a deliverer that has opened an approval and must now wait.

    Not a failure, so it is *not* caught by the generic handler in
    :func:`deliver_one` — a side-effecting sink that needs a human grant has
    done nothing wrong, and recording it as ``failed`` would both alarm the
    operator and lose the request id needed to resume.

    Carries the id so the outcome can be written back and later reconciled;
    the sink's work happens on the *second* pass, once a grant exists.
    """

    def __init__(self, request_id: str, *, detail: str = "") -> None:
        super().__init__(detail or f"awaiting approval {request_id}")
        self.request_id = request_id


class PartialDelivery(Exception):
    """Some records were written and some were not.

    Exists because a *side-effecting* sink cannot be all-or-nothing: by the
    time record 3 of 100 fails, the first two writes have already happened in
    the target system and cannot be rolled back. Reporting a plain failure
    would hide them, and reporting success would hide the gap — so the count
    travels with the error and both land in ``sink_delivery``.
    """

    def __init__(
        self, count: int, detail: str, *, run_ids: tuple[str, ...] = ()
    ) -> None:
        super().__init__(detail)
        self.count = count
        self.run_ids = run_ids


@dataclass(frozen=True, slots=True)
class SinkContext:
    """Everything a deliverer needs for one sink step of one run.

    Passed as a single object rather than positional arguments so adding
    context later (a governed-step result, an approval grant) does not
    change every deliverer signature.
    """

    #: The sink's non-secret settings, built from the registry's
    #: ``config_schema`` (e.g. ``{"corpus": "acme-eu/itsm"}``).
    config: dict[str, Any]
    #: Records the source run produced, **after** the pipeline's governed
    #: steps (P5) — a refused record never reaches a deliverer, and a
    #: redacted one arrives redacted. Pre-P5 pipelines declare no steps, so
    #: this is still the raw record list for them.
    records: list[dict[str, Any]]
    #: The pipeline being run (for tenant, name, source connection).
    pipeline: PipelineRecord
    #: The completed source run that produced ``records``.
    source_run: RunRecord
    #: The source connection. Sinks that re-enter the governed ingestion
    #: lane need its ``package_name`` — that is how the receiver resolves
    #: which ``IngestionSpec`` (corpus, doc-id field, fetch capability) the
    #: records belong to. ``None`` only when the instance was deleted
    #: mid-run.
    instance: ConnectorInstanceRecord | None = None
    #: P4: a verified human grant, set only on the *second* pass of a gated
    #: delivery (see :mod:`control_plane_api.pipeline_approvals`). Its presence
    #: is what distinguishes "resume this approved write" from "open an
    #: approval for it", so a deliverer never has to ask how it was invoked.
    approval_grant: Any = None
    #: P5: per-record :class:`DataClass` names, index-aligned with
    #: ``records``, or ``None`` when the pipeline declared no ``classify``
    #: step. Carried beside the records rather than stamped into them —
    #: a record flowing to a ``connection.write`` sink must not grow a
    #: platform field that would be posted into someone else's system.
    data_classes: list[str | None] = field(default_factory=list)

    @property
    def tenant_id(self) -> str:
        return self.pipeline.tenant_id

    @property
    def connector(self) -> str:
        """The source connector's package name, e.g. ``aws-s3``."""

        return self.instance.package_name if self.instance else ""


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """A richer return for deliverers that have more than a count to report.

    Returned rather than stashed on the deliverer, because a deliverer is a
    single long-lived instance shared by every pipeline: per-delivery state
    held on ``self`` would be read by the wrong run as soon as two fan-outs
    overlapped.
    """

    count: int
    #: Runtime runs this delivery started (``connection.write``'s audit trail).
    run_ids: tuple[str, ...] = ()


@runtime_checkable
class SinkDeliverer(Protocol):
    """Delivers a batch of records to one concrete sink.

    Returns the number of records accepted, or a :class:`DeliveryResult` when
    there is more to record. **Raises** to signal failure — the engine
    converts that into a ``failed`` outcome, so a deliverer never has to
    build result dicts or swallow its own errors.
    """

    async def deliver(self, ctx: SinkContext) -> int | DeliveryResult: ...


@dataclass(frozen=True, slots=True)
class SinkOutcome:
    """The result of one sink delivery, as stored in ``sink_delivery``."""

    sink_type: str
    status: str
    count: int = 0
    error: str | None = None
    #: P4: set when ``status`` is ``awaiting_approval``. The reconciler keys
    #: off it to ask the approvals service whether a grant has landed.
    approval_request_id: str | None = None
    #: P4: runtime run ids this sink dispatched. A ``connection.write``
    #: performs real side effects, so which runs it started has to be
    #: recorded — it is the audit trail for "what did this pipeline change?".
    run_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Wire/stored shape.

        ``sink`` is kept alongside ``sink_type`` for continuity with the P1
        rows the console already reads. The P4 fields are omitted when unset
        so a memory sink's row stays as small as it was.
        """

        out: dict[str, Any] = {
            "sink": self.sink_type,
            "sink_type": self.sink_type,
            "status": self.status,
            "count": self.count,
        }
        if self.error is not None:
            out["error"] = self.error
        if self.approval_request_id is not None:
            out["approval_request_id"] = self.approval_request_id
        if self.run_ids:
            out["run_ids"] = list(self.run_ids)
        return out

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> SinkOutcome:
        """Rebuild an outcome from a stored row (used by the reconciler)."""

        return cls(
            sink_type=str(row.get("sink_type") or row.get("sink") or ""),
            status=str(row.get("status") or ""),
            count=int(row.get("count") or 0),
            error=row.get("error"),
            approval_request_id=row.get("approval_request_id"),
            run_ids=tuple(row.get("run_ids") or ()),
        )


@dataclass
class SinkResolver:
    """Maps a pipeline's ``sink_type`` to the deliverer that runs it.

    A sink type with no registered deliverer resolves to ``None`` and its
    step is *skipped* rather than failed — the registry intentionally
    advertises ``planned`` types (``pgvector``, ``snowflake``, …) that a
    pipeline may legitimately reference before their runtime exists.
    """

    deliverers: dict[str, SinkDeliverer] = field(default_factory=dict)

    def register(self, sink_type: str, deliverer: SinkDeliverer) -> None:
        self.deliverers[sink_type] = deliverer

    def resolve(self, sink_type: str) -> SinkDeliverer | None:
        return self.deliverers.get(sink_type)


async def deliver_one(
    sink: dict[str, Any],
    *,
    records: list[dict[str, Any]],
    pipeline: PipelineRecord,
    source_run: RunRecord,
    resolver: SinkResolver,
    instance: ConnectorInstanceRecord | None = None,
    approval_grant: Any = None,
    data_classes: list[str | None] | None = None,
    no_records_reason: str = "run produced no records",
) -> SinkOutcome:
    """Run a single sink step, converting any failure into an outcome.

    Never raises: the engine's contract is that one sink cannot break the
    fan-out (or the results consumer that drives it).

    ``approval_grant`` is passed only by the approval reconciler resuming a
    delivery a human has authorised (P4). ``records`` are already
    post-governance (P5); ``no_records_reason`` lets the caller say *why*
    there are none, so "governance refused all 12" is not reported as the
    much more alarming "the source produced nothing".
    """

    sink_type = str(sink.get("sink_type") or "")
    deliverer = resolver.resolve(sink_type)
    if deliverer is None:
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_SKIPPED,
            error=f"no runtime for sink type {sink_type!r} yet",
        )
    if not records:
        return SinkOutcome(
            sink_type=sink_type, status=STATUS_SKIPPED, error=no_records_reason
        )

    ctx = SinkContext(
        config=dict(sink.get("config") or {}),
        records=records,
        pipeline=pipeline,
        source_run=source_run,
        instance=instance,
        approval_grant=approval_grant,
        data_classes=list(data_classes or [None] * len(records)),
    )
    try:
        result = await deliverer.deliver(ctx)
    except asyncio.CancelledError:  # shutdown — not a delivery failure
        raise
    except ApprovalRequired as pending:
        logger.info(
            "pipeline %s: sink %s awaiting approval %s",
            pipeline.id,
            sink_type,
            pending.request_id,
        )
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_AWAITING_APPROVAL,
            approval_request_id=pending.request_id,
            error=str(pending),
        )
    except PartialDelivery as partial:
        # Keep the count: the writes it reports already happened in the
        # target system, and a bare `failed` would imply none of them did.
        logger.warning(
            "pipeline %s: sink %s partially delivered (%d ok): %s",
            pipeline.id,
            sink_type,
            partial.count,
            partial,
        )
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_FAILED,
            count=partial.count,
            error=str(partial),
            run_ids=partial.run_ids,
        )
    except Exception as exc:
        logger.warning(
            "pipeline %s: sink %s failed: %s", pipeline.id, sink_type, exc, exc_info=True
        )
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_FAILED,
            error=f"{type(exc).__name__}: {exc}",
        )
    return _succeeded(sink_type, result)


def _succeeded(sink_type: str, result: int | DeliveryResult) -> SinkOutcome:
    """Normalise a deliverer's return value into an ``ok`` outcome."""

    if isinstance(result, DeliveryResult):
        return SinkOutcome(
            sink_type=sink_type,
            status=STATUS_OK,
            count=result.count,
            run_ids=result.run_ids,
        )
    return SinkOutcome(sink_type=sink_type, status=STATUS_OK, count=int(result))


#: Called after each sink step with the run's per-sink rows so far (padded to
#: full length with ``pending`` for sinks not yet attempted). Lets the caller
#: persist progress mid-fan-out; see :func:`apply_fan_out`.
Checkpoint = Callable[[list[dict[str, Any]]], Awaitable[None]]


def pending_row(sink: dict[str, Any]) -> dict[str, Any]:
    """The ``sink_delivery`` row for a sink that has not been attempted."""

    return {
        "sink": sink.get("sink_type"),
        "sink_type": sink.get("sink_type"),
        "status": "pending",
    }


def _attempted(row: dict[str, Any] | None, sink: dict[str, Any]) -> SinkOutcome | None:
    """The prior outcome for ``sink``, if it was already attempted.

    "Attempted" is any status other than ``pending`` — including ``failed``
    and ``awaiting_approval``. A resume must not re-run those: re-delivering a
    ``failed`` side-effecting sink would silently turn the engine's
    no-automatic-retry contract into a retry, and re-entering one parked on an
    approval would open a *second* request for work already awaiting a human.

    The ``sink_type`` must still match, because the rows are positional: if the
    pipeline was edited between the interruption and the resume, index *i* may
    no longer be the sink whose outcome was stored there, and trusting it would
    credit one sink with another's delivery.
    """

    if row is None:
        return None
    status = str(row.get("status") or "")
    if status in ("", "pending"):
        return None
    stored_type = str(row.get("sink_type") or row.get("sink") or "")
    if stored_type != str(sink.get("sink_type") or ""):
        return None
    return SinkOutcome.from_dict(row)


async def fan_out(
    *,
    pipeline: PipelineRecord,
    source_run: RunRecord,
    resolver: SinkResolver,
    instance: ConnectorInstanceRecord | None = None,
    resume_from: list[dict[str, Any]] | None = None,
    checkpoint: Checkpoint | None = None,
) -> tuple[list[SinkOutcome], Governance]:
    """Govern a completed run's records, then deliver them to every sink.

    Sequential on purpose. Sinks are few (one or two in practice) and a
    deterministic order keeps a run's ``sink_delivery`` list stable for the
    console and for tests; concurrency here would buy nothing but
    interleaved logs and simultaneous load on the same memory backend.

    The governed steps (P5) run **once, before the sink loop**, so every
    sink sees the same records: a per-sink transform would mean the memory
    corpus and the downstream ticket disagreed about what the source said.
    A step failure is not survivable — see :func:`run_steps`.

    Resumability
    ------------
    ``resume_from`` is a previous ``sink_delivery`` list, and any sink already
    carrying an outcome there is adopted rather than re-delivered.
    ``checkpoint`` is invoked after every sink so that progress is durable
    *before* the next one runs.

    Together they are what make an interrupted fan-out safe to re-drive: the
    engine used to write all outcomes in one final update, so a fan-out cut
    short after sink 1 of 2 left no record that sink 1 had happened — and
    re-running it delivered sink 1 a second time. The governed steps are pure,
    so re-running them on resume reproduces the same records and the same
    ``steps_applied`` audit.
    """

    governance = run_steps(pipeline, list(source_run.records or []))
    reason = _no_records_reason(source_run, governance)
    prior = list(resume_from or [])
    outcomes: list[SinkOutcome] = []
    for index, sink in enumerate(pipeline.sinks):
        done = _attempted(prior[index] if index < len(prior) else None, sink)
        if done is not None:
            logger.info(
                "pipeline %s: sink %s already %s, not re-delivering",
                pipeline.id,
                done.sink_type,
                done.status,
            )
            outcomes.append(done)
            continue
        outcomes.append(
            await deliver_one(
                sink,
                records=governance.records,
                pipeline=pipeline,
                source_run=source_run,
                resolver=resolver,
                instance=instance,
                data_classes=governance.data_classes,
                no_records_reason=reason,
            )
        )
        if checkpoint is not None:
            # Pad with `pending` so the row count always matches the pipeline's
            # sink list: a shorter list would read as "this pipeline has one
            # sink", not "one of two has run".
            await checkpoint(
                [o.as_dict() for o in outcomes]
                + [pending_row(s) for s in pipeline.sinks[index + 1 :]]
            )
    return outcomes, governance


def run_steps(
    pipeline: PipelineRecord, records: list[dict[str, Any]]
) -> Governance:
    """Apply a pipeline's governed steps, or fail the whole fan-out.

    Deliberately **not** isolated the way a sink is. A sink failing costs one
    delivery; a *governance* step failing means nobody knows whether the
    records are safe to send, and skipping it would let a pipeline bypass DLP
    by misconfiguring it. So a :class:`StepError` propagates out of the
    fan-out to :func:`apply_fan_out`, which reports every sink failed and
    delivers nothing.
    """

    return apply_steps(list(pipeline.steps or []), records)


def _no_records_reason(source_run: RunRecord, governance: Governance) -> str:
    """Why a sink is being skipped for want of records."""

    produced = len(source_run.records or [])
    if produced and not governance.records:
        return f"all {produced} record(s) refused by governance steps"
    return "run produced no records"


async def apply_fan_out(
    repo: Any,
    resolver: SinkResolver | None,
    record: RunRecord,
    *,
    pipeline_run_id: str | None = None,
) -> None:
    """Fan a completed pipeline source run out to its sinks, and record it.

    The single "on source run completed" hook, called from **both** lanes a
    run can finish through: the Kafka results consumer
    (``cf.results.*`` / ``cf.dlq.*``) and ``PATCH /v1/runs/{id}`` (used by
    externally orchestrated runs, e.g. the Temporal ingestion lane). A
    pipeline whose source completed through the lane this did *not* cover
    would leave its deliveries ``pending`` forever, so it lives here rather
    than on either caller.

    A no-op unless the run carries a ``pipeline_run_id`` (i.e. it was
    dispatched by ``POST /v1/pipelines/{id}:run`` rather than a plain
    ``:execute``) and a resolver is configured.

    ``pipeline_run_id`` overrides that back-link. Only the stall reconciler
    passes it, and it needs to: it arrives from the *other* direction, having
    found the pipeline run first, and a run whose back-link was never written
    is otherwise unrecoverable even though every record needed to deliver it is
    present. Callers on the completion path must not pass it — the back-link is
    what distinguishes a pipeline source run from a plain ``:execute``.

    Idempotent by the run's terminal state: re-delivering would duplicate
    writes, so a pipeline run that has already been finalised is skipped —
    which matters because both lanes may fire for one run.

    Best-effort: never raises. An unexpected repository error must not kill
    the consume loop or fail the caller's HTTP request. Individual *sink*
    failures are not errors here — the engine records them per-sink and
    rolls them into the run status.
    """

    target = pipeline_run_id or record.pipeline_run_id
    if resolver is None or not target:
        return
    try:
        prun = await repo.get_pipeline_run(target)
        if prun is None:
            return
        if prun.finished_at is not None or prun.status == STATUS_AWAITING_APPROVAL:
            # Already fanned out. Two distinct guards because a run parked on
            # an approval (P4) deliberately has no ``finished_at`` — it is
            # unfinished — yet re-entering would open a *second* approval for
            # side effects already pending a human decision.
            return
        pipeline = await repo.get_pipeline(prun.pipeline_id)
        if pipeline is None:  # pragma: no cover - pipeline deleted mid-run
            return

        steps_applied: list[dict[str, Any]] = []
        if record.status != "succeeded":
            # No records to push. Mark the deliveries skipped rather than
            # failed: the failure is the *source run's*, already reported on
            # the run itself, and a sink that was never attempted should not
            # look like a broken sink.
            outcomes = [
                SinkOutcome(
                    sink_type=str(s.get("sink_type") or ""),
                    status=STATUS_SKIPPED,
                    error=f"source run {record.status}",
                )
                for s in pipeline.sinks
            ]
            status = "failed"
        else:
            try:
                outcomes, governance = await fan_out(
                    pipeline=pipeline,
                    source_run=record,
                    resolver=resolver,
                    # Sinks that re-enter the governed ingestion lane need the
                    # source connector's package name to resolve its spec.
                    instance=await repo.get_connector_instance(record.instance_id),
                    # Adopt whatever a previous, interrupted attempt already
                    # delivered, and make each new delivery durable before the
                    # next one starts, so a re-drive resumes instead of
                    # repeating (see :func:`fan_out`).
                    resume_from=list(prun.sink_delivery or []),
                    checkpoint=_checkpointer(repo, prun.id),
                )
            except StepError as exc:
                # Governance could not be established, so nothing ships. Every
                # sink is failed with the same reason rather than skipped: a
                # skip reads as "nothing to do", and an operator must see that
                # a pipeline they believe is governed is not running at all.
                logger.warning(
                    "pipeline run %s: governed steps failed, delivering nothing: %s",
                    prun.id,
                    exc,
                )
                outcomes = [
                    SinkOutcome(
                        sink_type=str(s.get("sink_type") or ""),
                        status=STATUS_FAILED,
                        error=f"StepError: {exc}",
                    )
                    for s in pipeline.sinks
                ]
                status = "failed"
            else:
                steps_applied = [o.as_dict() for o in governance.outcomes]
                status = roll_up_status(outcomes)

        await repo.update_pipeline_run(
            prun.model_copy(
                update={
                    "status": status,
                    "sink_delivery": [o.as_dict() for o in outcomes],
                    "steps_applied": steps_applied,
                    "dlq": [
                        o.as_dict() for o in outcomes if o.status == STATUS_FAILED
                    ],
                    "error_type": record.error_type,
                    "error_message": record.error_message,
                    # Left unset while an approval is outstanding: the run has
                    # not finished, and the reconciler uses its absence to
                    # know there is still work to resume.
                    "finished_at": (
                        None
                        if status == STATUS_AWAITING_APPROVAL
                        else datetime.now(UTC)
                    ),
                }
            )
        )
        logger.info(
            "pipeline run %s: fan-out %s (%s)",
            prun.id,
            status,
            ", ".join(f"{o.sink_type}={o.status}" for o in outcomes) or "no sinks",
        )
    except Exception:  # pragma: no cover - never break the caller
        logger.exception(
            "pipeline sink fan-out failed for run %s (pipeline_run=%s)",
            record.id,
            record.pipeline_run_id,
        )


def _checkpointer(repo: Any, pipeline_run_id: str) -> Checkpoint:
    """A :data:`Checkpoint` that persists ``sink_delivery`` mid-fan-out.

    Re-reads the run each time rather than closing over the copy the caller
    holds, because the approval reconciler may have written to the same row.
    Writes *only* ``sink_delivery``: the run stays ``running`` until the final
    roll-up, which is what stops a checkpoint from looking like a verdict.

    Never raises. A checkpoint is an optimisation — losing one costs a repeated
    delivery on resume, whereas failing the fan-out because bookkeeping
    hiccuped would cost the remaining sinks entirely.
    """

    async def checkpoint(rows: list[dict[str, Any]]) -> None:
        try:
            fresh = await repo.get_pipeline_run(pipeline_run_id)
            if fresh is None:  # pragma: no cover - deleted mid-fan-out
                return
            await repo.update_pipeline_run(
                fresh.model_copy(update={"sink_delivery": rows})
            )
        except Exception:  # pragma: no cover - best-effort progress marker
            logger.warning(
                "pipeline run %s: could not checkpoint sink progress",
                pipeline_run_id,
                exc_info=True,
            )

    return checkpoint


def roll_up_status(outcomes: list[SinkOutcome]) -> str:
    """Collapse per-sink outcomes into a ``PipelineRunRecord.status``.

    ``failed`` if any sink failed, else ``succeeded`` — a skip is not a
    failure. The per-sink detail survives in ``sink_delivery`` either way,
    which is where "memory landed, webhook didn't" is actually readable.

    ``awaiting_approval`` wins over both (P4): while any sink still needs a
    grant the run is *not* finished, and reporting it as ``failed`` would
    invite an operator to retry a pipeline that is merely waiting — creating
    a second approval for the same work. It outranks a sibling's failure for
    the same reason: the run has unfinished business either way, and the
    failure is still visible per-sink.
    """

    if any(o.status == STATUS_AWAITING_APPROVAL for o in outcomes):
        return STATUS_AWAITING_APPROVAL
    if any(o.status == STATUS_FAILED for o in outcomes):
        return "failed"
    return "succeeded"


__all__ = [
    "STATUS_FAILED",
    "STATUS_OK",
    "STATUS_SKIPPED",
    "SinkContext",
    "SinkDeliverer",
    "SinkOutcome",
    "SinkResolver",
    "apply_fan_out",
    "deliver_one",
    "fan_out",
    "roll_up_status",
    "run_steps",
]

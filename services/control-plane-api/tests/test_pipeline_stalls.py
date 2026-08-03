"""Pipeline run durability — resumable fan-out + the stall reconciler.

The bug class these cover: a pipeline run could be stranded at ``running``
forever. ``apply_fan_out`` swallows every exception by design (it must never
kill the Kafka consume loop), the results consumer auto-commits offsets on a
timer rather than after the handler, and the pipeline run row is created before
its source run in a separate transaction. Each of those leaves a run that
nothing was watching.

Two mechanisms answer it, and both need pinning down:

* **Resumable fan-out** — per-sink outcomes are checkpointed as they land, and a
  re-drive adopts them instead of re-delivering. Without this, recovery would
  duplicate side effects, which is worse than the stall.
* **The stall reconciler** — claims ``running`` runs, re-drives the ones whose
  source is already terminal, gives up on the unrecoverable with a bounded
  budget.

Everything here uses fake deliverers and the in-memory repository, so no broker
or memory backend is involved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from control_plane_api.pipeline_sinks import (
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    SinkContext,
    SinkResolver,
    apply_fan_out,
    fan_out,
)
from control_plane_api.pipeline_stalls import (
    ERROR_EXHAUSTED,
    ERROR_NO_SOURCE,
    ERROR_PIPELINE_GONE,
    PipelineStallReconciler,
)
from control_plane_api.records import (
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import InMemoryRepository

RECORDS = [{"key": "a.txt"}, {"key": "b.txt"}]


class RecordingSink:
    def __init__(self) -> None:
        self.calls: list[SinkContext] = []

    async def deliver(self, ctx: SinkContext) -> int:
        self.calls.append(ctx)
        return len(ctx.records)


class CrashingSink:
    """Delivers the first ``ok_before`` times, then stops the fan-out dead.

    Raises :class:`BaseException` rather than ``Exception`` so it escapes
    ``deliver_one``'s handler and interrupts the fan-out mid-loop — which is the
    shape of a real process death, and is not something a sink failure can
    simulate (a failure is *recorded*, which is precisely the difference).
    """

    def __init__(self, ok_before: int = 1) -> None:
        self.ok_before = ok_before
        self.calls = 0

    async def deliver(self, ctx: SinkContext) -> int:
        self.calls += 1
        if self.calls > self.ok_before:
            raise BaseException("process died mid-fan-out")
        return len(ctx.records)


def _pipeline(*sinks: dict) -> PipelineRecord:
    return PipelineRecord(
        tenant_id="acme",
        name="p",
        source={"connection_id": "c1", "capability": "sync_objects"},
        sinks=list(sinks),
    )


def _run(**overrides) -> RunRecord:
    base = {
        "tenant_id": "acme",
        "instance_id": "c1",
        "capability": "sync_objects",
        "status": "succeeded",
        "records": RECORDS,
    }
    base.update(overrides)
    return RunRecord(**base)


async def _seed(
    repo: InMemoryRepository,
    *sinks: dict,
    source_status: str = "succeeded",
    started_at: datetime | None = None,
    with_source: bool = True,
    **prun_overrides,
) -> tuple[PipelineRunRecord, RunRecord | None]:
    """A pipeline + a `running` pipeline run + (optionally) its source run."""

    pipeline = _pipeline(*sinks)
    await repo.create_pipeline(pipeline)
    prun = PipelineRunRecord(
        pipeline_id=pipeline.id,
        tenant_id=pipeline.tenant_id,
        status="running",
        sink_delivery=[
            {"sink": s["sink_type"], "sink_type": s["sink_type"], "status": "pending"}
            for s in sinks
        ],
        started_at=started_at or datetime.now(UTC) - timedelta(hours=1),
        **prun_overrides,
    )
    run: RunRecord | None = None
    if with_source:
        run = _run(status=source_status, pipeline_run_id=prun.id)
        prun = prun.model_copy(update={"run_ids": [run.id]})
    await repo.create_pipeline_run(prun)
    if run is not None:
        await repo.create_run(run)
    return prun, run


def _reconciler(
    repo: InMemoryRepository, resolver: SinkResolver | None = None, **kwargs
) -> PipelineStallReconciler:
    return PipelineStallReconciler(
        repository=repo,
        sink_resolver=resolver if resolver is not None else SinkResolver(),
        # Zero grace so a seeded run is immediately a candidate; the grace
        # itself is covered by its own test.
        grace_seconds=0.0,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Layer 1 — resumable fan-out
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fan_out_checkpoints_each_sink_as_it_lands() -> None:
    """Progress must be durable *before* the next sink runs.

    This is what makes recovery possible at all: the engine used to write every
    outcome in one final update, so an interruption left no evidence that the
    earlier sinks had delivered.
    """

    seen: list[list[dict]] = []

    async def checkpoint(rows: list[dict]) -> None:
        seen.append([dict(r) for r in rows])

    resolver = SinkResolver()
    resolver.register("cognee", RecordingSink())
    resolver.register("outbound-webhook", RecordingSink())

    await fan_out(
        pipeline=_pipeline({"sink_type": "cognee"}, {"sink_type": "outbound-webhook"}),
        source_run=_run(),
        resolver=resolver,
        checkpoint=checkpoint,
    )

    assert len(seen) == 2, "one checkpoint per sink"
    # First checkpoint: sink 1 done, sink 2 still declared and pending — the row
    # count always matches the pipeline's sink list.
    assert [r["status"] for r in seen[0]] == [STATUS_OK, "pending"]
    assert [r["status"] for r in seen[1]] == [STATUS_OK, STATUS_OK]


@pytest.mark.asyncio
async def test_resume_adopts_delivered_sinks_and_only_runs_the_rest() -> None:
    first, second = RecordingSink(), RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", first)
    resolver.register("outbound-webhook", second)

    outcomes, _ = await fan_out(
        pipeline=_pipeline({"sink_type": "cognee"}, {"sink_type": "outbound-webhook"}),
        source_run=_run(),
        resolver=resolver,
        resume_from=[
            {"sink_type": "cognee", "status": STATUS_OK, "count": 2},
            {"sink_type": "outbound-webhook", "status": "pending"},
        ],
    )

    assert first.calls == [], "an already-delivered sink must not run again"
    assert len(second.calls) == 1
    assert [(o.sink_type, o.status, o.count) for o in outcomes] == [
        ("cognee", STATUS_OK, 2),
        ("outbound-webhook", STATUS_OK, 2),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [STATUS_FAILED, STATUS_SKIPPED, "awaiting_approval"])
async def test_resume_does_not_retry_any_attempted_sink(status: str) -> None:
    """Only ``pending`` is unattempted; every other status is left alone.

    Re-running a ``failed`` sink would quietly convert the engine's
    no-automatic-retry contract into a retry, and re-running one parked on an
    approval would open a second request for work already awaiting a human.
    """

    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)

    outcomes, _ = await fan_out(
        pipeline=_pipeline({"sink_type": "cognee"}),
        source_run=_run(),
        resolver=resolver,
        resume_from=[{"sink_type": "cognee", "status": status}],
    )

    assert sink.calls == []
    assert outcomes[0].status == status


@pytest.mark.asyncio
async def test_resume_ignores_a_stored_row_for_a_different_sink() -> None:
    """Rows are positional, so a pipeline edited mid-flight must not confuse it.

    Crediting sink *i* with the outcome stored at index *i* by an earlier,
    differently-shaped pipeline would mark a delivery that never happened.
    """

    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)

    outcomes, _ = await fan_out(
        pipeline=_pipeline({"sink_type": "cognee"}),
        source_run=_run(),
        resolver=resolver,
        resume_from=[{"sink_type": "outbound-webhook", "status": STATUS_OK}],
    )

    assert len(sink.calls) == 1, "the stored row belongs to another sink"
    assert outcomes[0].status == STATUS_OK


@pytest.mark.asyncio
async def test_interrupted_fan_out_leaves_the_first_sink_recorded() -> None:
    """End to end: an interruption is survivable because progress persisted."""

    repo = InMemoryRepository()
    good, doomed = RecordingSink(), CrashingSink(ok_before=0)
    resolver = SinkResolver()
    resolver.register("cognee", good)
    resolver.register("outbound-webhook", doomed)
    prun, run = await _seed(repo, {"sink_type": "cognee"}, {"sink_type": "outbound-webhook"})
    assert run is not None

    with pytest.raises(BaseException, match="process died"):
        await apply_fan_out(repo, resolver, run)

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    # Still running: no roll-up happened, so the reconciler will find it.
    assert stored.status == "running"
    assert stored.finished_at is None
    assert [r["status"] for r in stored.sink_delivery] == [STATUS_OK, "pending"]

    # Recovery re-drives it: the survivor is adopted, only the failed one runs.
    resolver.register("outbound-webhook", RecordingSink())
    await apply_fan_out(repo, resolver, run)

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert len(good.calls) == 1, "the delivered sink was not delivered twice"


# ---------------------------------------------------------------------------
# Layer 2 — the stall reconciler
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reconciler_redrives_a_run_whose_source_already_finished() -> None:
    """The core case: the completion hook was lost, so nothing fanned out."""

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun, _ = await _seed(repo, {"sink_type": "cognee"})

    assert await _reconciler(repo, resolver).tick() == 1

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert stored.sink_delivery[0]["status"] == STATUS_OK
    assert len(sink.calls) == 1
    assert stored.reconcile_attempts == 1


@pytest.mark.asyncio
async def test_reconciler_leaves_a_healthy_in_flight_run_alone() -> None:
    """A source still executing is not a stall, and costs no attempt budget."""

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun, _ = await _seed(repo, {"sink_type": "cognee"}, source_status="running")

    assert await _reconciler(repo, resolver).tick() == 0

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "running"
    assert sink.calls == []
    assert stored.reconcile_attempts == 0, "inspection must not spend the budget"


@pytest.mark.asyncio
async def test_grace_period_protects_a_young_run() -> None:
    """Inside the grace window a `running` run is simply healthy."""

    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("cognee", RecordingSink())
    prun, _ = await _seed(repo, {"sink_type": "cognee"}, started_at=datetime.now(UTC))

    reconciler = PipelineStallReconciler(
        repository=repo, sink_resolver=resolver, grace_seconds=300.0
    )
    assert await reconciler.tick() == 0

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None and stored.status == "running"


@pytest.mark.asyncio
async def test_run_with_no_source_is_failed_once_past_the_deadline() -> None:
    """The orphan window: the run row was written, its source never was."""

    repo = InMemoryRepository()
    prun, _ = await _seed(
        repo,
        {"sink_type": "cognee"},
        with_source=False,
        started_at=datetime.now(UTC) - timedelta(days=1),
    )

    assert await _reconciler(repo).tick() == 1

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_type == ERROR_NO_SOURCE
    # A sink that will never be attempted must not still read as pending.
    assert stored.sink_delivery[0]["status"] == STATUS_FAILED
    assert stored.dlq and stored.dlq[0]["sink_type"] == "cognee"
    assert stored.finished_at is not None


@pytest.mark.asyncio
async def test_run_with_no_source_is_left_alone_before_the_deadline() -> None:
    """Recovering late beats failing a run that might yet be dispatched."""

    repo = InMemoryRepository()
    prun, _ = await _seed(
        repo,
        {"sink_type": "cognee"},
        with_source=False,
        started_at=datetime.now(UTC) - timedelta(minutes=5),
    )

    assert await _reconciler(repo).tick() == 0

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None and stored.status == "running"


@pytest.mark.asyncio
async def test_source_stuck_pending_past_the_deadline_is_failed() -> None:
    """Dispatch never landed, so the source will never report anything."""

    repo = InMemoryRepository()
    prun, _ = await _seed(
        repo,
        {"sink_type": "cognee"},
        source_status="pending",
        started_at=datetime.now(UTC) - timedelta(days=1),
    )

    assert await _reconciler(repo).tick() == 1

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_type == ERROR_NO_SOURCE
    assert "never dispatched" in (stored.error_message or "")


@pytest.mark.asyncio
async def test_attempts_are_bounded_and_the_run_is_finally_failed() -> None:
    """A permanently broken recovery must surface, not churn forever."""

    repo = InMemoryRepository()
    resolver = SinkResolver()
    # A sink that *fails* is recorded and terminal, so to model a fan-out that
    # never completes we crash out of it every time.
    resolver.register("cognee", CrashingSink(ok_before=0))
    prun, _ = await _seed(repo, {"sink_type": "cognee"})
    reconciler = _reconciler(repo, resolver, max_attempts=3, tick_seconds=0.0)

    for expected in (1, 2, 3):
        with pytest.raises(BaseException, match="process died"):
            await reconciler.tick()
        stored = await repo.get_pipeline_run(prun.id)
        assert stored is not None
        assert stored.reconcile_attempts == expected
        assert stored.status == "running"

    # Budget spent: the next pass gives up instead of trying again.
    assert await reconciler.tick() == 1
    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_type == ERROR_EXHAUSTED
    assert "3 recovery attempts" in (stored.error_message or "")


@pytest.mark.asyncio
async def test_attempt_is_recorded_before_the_retry_runs() -> None:
    """A crash-looping recovery must still consume its budget.

    Counting *after* a successful re-drive would mean an attempt that dies
    mid-flight is free, and the loop would retry without limit — exactly the
    behaviour the bound exists to prevent.
    """

    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("cognee", CrashingSink(ok_before=0))
    prun, _ = await _seed(repo, {"sink_type": "cognee"})

    with pytest.raises(BaseException, match="process died"):
        await _reconciler(repo, resolver).tick()

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.reconcile_attempts == 1
    assert stored.next_reconcile_at is not None, "backoff must be persisted too"


@pytest.mark.asyncio
async def test_backoff_defers_the_next_attempt() -> None:
    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("cognee", CrashingSink(ok_before=0))
    prun, _ = await _seed(repo, {"sink_type": "cognee"})
    reconciler = _reconciler(repo, resolver, tick_seconds=60.0)

    with pytest.raises(BaseException, match="process died"):
        await reconciler.tick()

    # The backoff is in the future, so a tick right now claims nothing.
    assert await reconciler.tick() == 0
    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None and stored.reconcile_attempts == 1


@pytest.mark.asyncio
async def test_run_recovers_even_without_the_source_backlink() -> None:
    """Found on the live stack: a stalled run whose source lacks the back-link.

    ``apply_fan_out`` normally follows ``RunRecord.pipeline_run_id`` to decide
    *which* pipeline run to finalise, and returns silently when it is absent —
    so a run missing it would be re-driven forever without effect and then
    reported as exhausted, despite every record needed to deliver it being
    present. The reconciler already knows the pipeline run, so it says so.
    """

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun, run = await _seed(repo, {"sink_type": "cognee"})
    assert run is not None
    await repo.update_run(run.model_copy(update={"pipeline_run_id": None}))

    assert await _reconciler(repo, resolver).tick() == 1

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert len(sink.calls) == 1


@pytest.mark.asyncio
async def test_deleted_pipeline_fails_the_run_immediately() -> None:
    """Also found live. Unrecoverable, and decidable without spending a try."""

    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("cognee", RecordingSink())
    prun, _ = await _seed(repo, {"sink_type": "cognee"})
    await repo.delete_pipeline(prun.pipeline_id)

    assert await _reconciler(repo, resolver).tick() == 1

    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error_type == ERROR_PIPELINE_GONE
    assert stored.reconcile_attempts == 0, "no attempt should be spent"
    assert stored.sink_delivery[0]["status"] == STATUS_FAILED


@pytest.mark.asyncio
async def test_completion_lanes_still_need_the_backlink() -> None:
    """The override must not leak into the normal path.

    The back-link is what distinguishes a pipeline source run from a plain
    ``:execute``; if ``apply_fan_out`` stopped requiring it, every ordinary run
    would start looking for sinks to deliver to.
    """

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun, run = await _seed(repo, {"sink_type": "cognee"})
    assert run is not None
    stripped = run.model_copy(update={"pipeline_run_id": None})

    await apply_fan_out(repo, resolver, stripped)

    assert sink.calls == []
    stored = await repo.get_pipeline_run(prun.id)
    assert stored is not None and stored.status == "running"


@pytest.mark.asyncio
async def test_a_finished_run_is_never_reconciled() -> None:
    """Terminal runs are out of scope; the claim filters on status."""

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun, run = await _seed(repo, {"sink_type": "cognee"})
    assert run is not None
    await repo.update_pipeline_run(
        prun.model_copy(update={"status": "succeeded", "finished_at": datetime.now(UTC)})
    )

    assert await _reconciler(repo, resolver).tick() == 0
    assert sink.calls == []


# ---------------------------------------------------------------------------
# The shared claim
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claim_is_exclusive_so_two_replicas_cannot_both_recover() -> None:
    """The property the whole multi-replica story rests on."""

    repo = InMemoryRepository()
    await _seed(repo, {"sink_type": "cognee"})
    now = datetime.now(UTC)

    first = await repo.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )
    second = await repo.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )

    assert len(first) == 1
    assert second == [], "the second sweeper must see no work"


@pytest.mark.asyncio
async def test_claim_returns_the_lease_it_just_wrote() -> None:
    """Callers write claimed records back; a stale value would free the lease."""

    repo = InMemoryRepository()
    await _seed(repo, {"sink_type": "cognee"})
    now = datetime.now(UTC)

    claimed = await repo.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )

    assert claimed[0].next_reconcile_at == now + timedelta(seconds=30)
    # Writing it back unchanged must not make it claimable again.
    await repo.update_pipeline_run(claimed[0])
    assert (
        await repo.claim_pipeline_runs_for_reconcile(status="running", now=now, lease_seconds=30.0)
        == []
    )


@pytest.mark.asyncio
async def test_claim_becomes_available_again_once_the_lease_lapses() -> None:
    """A replica that dies holding a claim delays recovery, never blocks it."""

    repo = InMemoryRepository()
    await _seed(repo, {"sink_type": "cognee"})
    now = datetime.now(UTC)

    assert await repo.claim_pipeline_runs_for_reconcile(
        status="running", now=now, lease_seconds=30.0
    )
    later = now + timedelta(seconds=31)
    assert await repo.claim_pipeline_runs_for_reconcile(
        status="running", now=later, lease_seconds=30.0
    )


@pytest.mark.asyncio
async def test_claim_filters_by_status_and_staleness() -> None:
    repo = InMemoryRepository()
    await _seed(repo, {"sink_type": "cognee"}, started_at=datetime.now(UTC))
    now = datetime.now(UTC)

    assert (
        await repo.claim_pipeline_runs_for_reconcile(
            status="awaiting_approval", now=now, lease_seconds=30.0
        )
        == []
    ), "status must match"
    assert (
        await repo.claim_pipeline_runs_for_reconcile(
            status="running",
            now=now,
            lease_seconds=30.0,
            stale_before=now - timedelta(minutes=5),
        )
        == []
    ), "a young run is not stale"

"""Pipeline plane P2 — per-pipeline sink resolution + fan-out.

Covers the P2 deliverable ("per-pipeline sink resolution at run time …
enable fan-out") at the two levels it is worth pinning down:

* the **engine** (:mod:`control_plane_api.pipeline_sinks`) — resolution,
  isolation between sinks, and how outcomes roll up into a run status;
* the **hook** — that a completed *pipeline source* run drives that engine
  from the results consumer, and an ordinary ``:execute`` run does not.

Both use fake deliverers, so nothing here needs a broker, a Vault, or a
memory backend — which is the whole point of keeping the engine free of
transports (see that module's docstring).
"""

from __future__ import annotations

import pytest
from control_plane_api.pipeline_sinks import (
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    SinkContext,
    SinkResolver,
    apply_fan_out,
    fan_out,
    roll_up_status,
)
from control_plane_api.records import (
    PipelineRecord,
    PipelineRunRecord,
    RunRecord,
)
from control_plane_api.repository import InMemoryRepository
from control_plane_api.run_results_consumer import RunResultsConsumer

RECORDS = [{"key": "a.txt"}, {"key": "b.txt"}]


class RecordingSink:
    """Deliverer that accepts everything and remembers what it saw."""

    def __init__(self) -> None:
        self.calls: list[SinkContext] = []

    async def deliver(self, ctx: SinkContext) -> int:
        self.calls.append(ctx)
        return len(ctx.records)


class ExplodingSink:
    """Deliverer that always fails, to prove sinks are isolated."""

    async def deliver(self, ctx: SinkContext) -> int:
        raise RuntimeError("endpoint refused the delivery")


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


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fan_out_delivers_records_and_config_to_each_sink() -> None:
    cognee, webhook = RecordingSink(), RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", cognee)
    resolver.register("outbound-webhook", webhook)

    pipeline = _pipeline(
        {"sink_type": "cognee", "config": {"corpus": "acme/s3"}},
        {"sink_type": "outbound-webhook", "config": {"url": "https://x.test/h"}},
    )
    outcomes, _ = await fan_out(
        pipeline=pipeline, source_run=_run(), resolver=resolver
    )

    assert [(o.sink_type, o.status, o.count) for o in outcomes] == [
        ("cognee", STATUS_OK, 2),
        ("outbound-webhook", STATUS_OK, 2),
    ]
    assert roll_up_status(outcomes) == "succeeded"
    # Each sink sees its own config and the source run's records.
    assert cognee.calls[0].config == {"corpus": "acme/s3"}
    assert webhook.calls[0].config == {"url": "https://x.test/h"}
    assert cognee.calls[0].records == RECORDS
    assert cognee.calls[0].tenant_id == "acme"


@pytest.mark.asyncio
async def test_sink_type_with_no_runtime_is_skipped_not_failed() -> None:
    """A ``planned`` registry type may legitimately be referenced."""

    outcomes, _ = await fan_out(
        pipeline=_pipeline({"sink_type": "pgvector", "config": {"dsn": "x"}}),
        source_run=_run(),
        resolver=SinkResolver(),
    )
    assert outcomes[0].status == STATUS_SKIPPED
    assert "no runtime" in (outcomes[0].error or "")
    # A skip must not fail the run.
    assert roll_up_status(outcomes) == "succeeded"


@pytest.mark.asyncio
async def test_run_with_no_records_skips_delivery() -> None:
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)

    outcomes, _ = await fan_out(
        pipeline=_pipeline({"sink_type": "cognee"}),
        source_run=_run(records=[]),
        resolver=resolver,
    )
    assert outcomes[0].status == STATUS_SKIPPED
    assert sink.calls == []


@pytest.mark.asyncio
async def test_one_failing_sink_does_not_stop_its_siblings() -> None:
    good = RecordingSink()
    resolver = SinkResolver()
    resolver.register("outbound-webhook", ExplodingSink())
    resolver.register("cognee", good)

    pipeline = _pipeline(
        {"sink_type": "outbound-webhook"}, {"sink_type": "cognee"}
    )
    outcomes, _ = await fan_out(
        pipeline=pipeline, source_run=_run(), resolver=resolver
    )

    assert outcomes[0].status == STATUS_FAILED
    assert "endpoint refused" in (outcomes[0].error or "")
    # The sibling still ran — that isolation is the point.
    assert outcomes[1].status == STATUS_OK
    assert len(good.calls) == 1
    # Any failure fails the run, but the successful delivery is still recorded.
    assert roll_up_status(outcomes) == "failed"


# ---------------------------------------------------------------------------
# Hook: results consumer drives the fan-out
# ---------------------------------------------------------------------------


async def _seed(repo: InMemoryRepository, *sinks: dict) -> tuple[str, str]:
    """Persist a pipeline + pipeline run + linked source run; return their ids."""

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
    )
    run = _run(status="pending", records=[], pipeline_run_id=prun.id,
               external_run_id="rt-1")
    prun = prun.model_copy(update={"run_ids": [run.id]})
    await repo.create_pipeline_run(prun)
    await repo.create_run(run)
    return prun.id, run.id


def _consumer(repo: InMemoryRepository, resolver: SinkResolver) -> RunResultsConsumer:
    return RunResultsConsumer(
        repository=repo,
        bootstrap_servers="",  # disabled: we drive apply_result directly
        group_id="test",
        connectors=[],
        sink_resolver=resolver,
    )


@pytest.mark.asyncio
async def test_completed_source_run_fans_out_to_pipeline_sinks() -> None:
    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun_id, _ = await _seed(repo, {"sink_type": "cognee", "config": {"corpus": "c"}})

    updated = await _consumer(repo, resolver).apply_result(
        {"run_id": "rt-1", "status": "ok", "records": RECORDS}
    )

    assert updated is not None and updated.status == "succeeded"
    # The records the run produced are what reached the sink.
    assert sink.calls[0].records == RECORDS

    prun = await repo.get_pipeline_run(prun_id)
    assert prun is not None
    assert prun.status == "succeeded"
    assert prun.sink_delivery == [
        {"sink": "cognee", "sink_type": "cognee", "status": STATUS_OK, "count": 2}
    ]
    assert prun.dlq == []
    assert prun.finished_at is not None


@pytest.mark.asyncio
async def test_failed_source_run_skips_sinks_and_fails_the_pipeline_run() -> None:
    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun_id, _ = await _seed(repo, {"sink_type": "cognee"})

    await _consumer(repo, resolver).apply_result(
        {
            "run_id": "rt-1",
            "status": "terminal_error",
            "error_type": "AuthError",
            "error_message": "token expired",
        }
    )

    prun = await repo.get_pipeline_run(prun_id)
    assert prun is not None
    assert prun.status == "failed"
    assert prun.error_type == "AuthError"
    # Nothing was attempted — a sink never tried must not look broken.
    assert sink.calls == []
    assert prun.sink_delivery[0]["status"] == STATUS_SKIPPED


@pytest.mark.asyncio
async def test_failing_sink_is_recorded_in_the_pipeline_run_dlq() -> None:
    repo = InMemoryRepository()
    resolver = SinkResolver()
    resolver.register("outbound-webhook", ExplodingSink())
    prun_id, _ = await _seed(repo, {"sink_type": "outbound-webhook"})

    await _consumer(repo, resolver).apply_result(
        {"run_id": "rt-1", "status": "ok", "records": RECORDS}
    )

    prun = await repo.get_pipeline_run(prun_id)
    assert prun is not None
    assert prun.status == "failed"
    assert len(prun.dlq) == 1
    assert prun.dlq[0]["sink_type"] == "outbound-webhook"
    assert "endpoint refused" in prun.dlq[0]["error"]


@pytest.mark.asyncio
async def test_ordinary_execute_run_triggers_no_fan_out() -> None:
    """A run with no ``pipeline_run_id`` is not a pipeline source run."""

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    await repo.create_run(_run(status="pending", records=[], external_run_id="rt-9"))

    updated = await _consumer(repo, resolver).apply_result(
        {"run_id": "rt-9", "status": "ok", "records": RECORDS}
    )

    assert updated is not None and updated.status == "succeeded"
    assert sink.calls == []


@pytest.mark.asyncio
async def test_fan_out_runs_once_when_both_completion_lanes_fire() -> None:
    """Whichever lane finalizes the source run first owns the delivery.

    A run can complete through the Kafka consumer *or* ``PATCH /v1/runs``.
    Both call the same hook, so without the finished-at guard a run seen by
    both would write to every sink twice.
    """

    repo = InMemoryRepository()
    sink = RecordingSink()
    resolver = SinkResolver()
    resolver.register("cognee", sink)
    prun_id, run_id = await _seed(repo, {"sink_type": "cognee"})

    await _consumer(repo, resolver).apply_result(
        {"run_id": "rt-1", "status": "ok", "records": RECORDS}
    )
    assert len(sink.calls) == 1

    # Replay the completion through the other lane's shared entry point.
    run = await repo.get_run(run_id)
    assert run is not None
    await apply_fan_out(repo, resolver, run)

    assert len(sink.calls) == 1
    prun = await repo.get_pipeline_run(prun_id)
    assert prun is not None and prun.status == "succeeded"


@pytest.mark.asyncio
async def test_fan_out_without_a_resolver_is_a_no_op() -> None:
    """No memory-sink receiver configured must not fail the caller."""

    repo = InMemoryRepository()
    _, run_id = await _seed(repo, {"sink_type": "cognee"})
    run = await repo.get_run(run_id)
    assert run is not None

    await apply_fan_out(repo, None, run.model_copy(update={"status": "succeeded"}))

"""#1b — the cf.results.* -> runs-table bridge.

Unit-tests the correlation + status mapping in ``RunResultsConsumer``
without a Kafka broker (via ``apply_result``), plus the repository
lookup it relies on (``get_run_by_external_id``).
"""

from __future__ import annotations

import pytest

from control_plane_api.records import ConnectorInstanceRecord, RunRecord
from control_plane_api.repository import InMemoryRepository
from control_plane_api.routers.lineage import LineageCollector
from control_plane_api.run_results_consumer import RunResultsConsumer


def _consumer(
    repo: InMemoryRepository, lineage_collector: LineageCollector | None = None
) -> RunResultsConsumer:
    # bootstrap/connectors empty -> consumer is "disabled" for the Kafka
    # loop, but apply_result() works regardless (that's the unit under test).
    return RunResultsConsumer(
        repository=repo,
        bootstrap_servers="",
        group_id="test",
        connectors=[],
        lineage_collector=lineage_collector,
    )


async def _seed_run(repo: InMemoryRepository, *, external_run_id: str) -> RunRecord:
    run = RunRecord(
        tenant_id="dev",
        instance_id="inst-1",
        capability="stream_changes",
        external_run_id=external_run_id,
    )
    return await repo.create_run(run)


@pytest.mark.asyncio
async def test_lookup_by_external_id() -> None:
    repo = InMemoryRepository()
    run = await _seed_run(repo, external_run_id="run-abc")

    found = await repo.get_run_by_external_id("run-abc")
    assert found is not None
    assert found.id == run.id

    assert await repo.get_run_by_external_id("run-missing") is None


@pytest.mark.asyncio
async def test_ok_result_marks_succeeded() -> None:
    repo = InMemoryRepository()
    run = await _seed_run(repo, external_run_id="run-ok")

    updated = await _consumer(repo).apply_result(
        {
            "run_id": "run-ok",
            "tenant": "dev",
            "connector": "postgres-cdc",
            "capability": "stream_changes",
            "status": "ok",
            "records": [{"op": "insert", "primary_key": {"id": 1}}],
            "attempts": 1,
        }
    )

    assert updated is not None
    persisted = await repo.get_run(run.id)
    assert persisted is not None
    assert persisted.status == "succeeded"
    assert persisted.records == [{"op": "insert", "primary_key": {"id": 1}}]
    assert persisted.finished_at is not None
    assert persisted.error_type is None


@pytest.mark.asyncio
async def test_retryable_error_marks_failed_with_error() -> None:
    repo = InMemoryRepository()
    run = await _seed_run(repo, external_run_id="run-retry")

    await _consumer(repo).apply_result(
        {
            "run_id": "run-retry",
            "status": "retryable_error",
            "records": [],
            "error_type": "TransientTargetError",
            "error_message": "connection reset",
            "attempts": 2,
        }
    )

    persisted = await repo.get_run(run.id)
    assert persisted is not None
    assert persisted.status == "failed"
    assert persisted.error_type == "TransientTargetError"
    assert persisted.error_message == "connection reset"
    assert persisted.attempts == 2


@pytest.mark.asyncio
async def test_dlq_envelope_marks_failed_with_error() -> None:
    # Terminal failures arrive on cf.dlq.* wrapped in a
    # {"request": ..., "result": RunResult} envelope. The consumer must
    # unwrap it so the run transitions out of ``pending`` (otherwise a
    # bad upstream token would hang the console forever).
    repo = InMemoryRepository()
    run = await _seed_run(repo, external_run_id="run-dlq")

    updated = await _consumer(repo).apply_result(
        {
            "request": {
                "run_id": "run-dlq",
                "connector": "github",
                "capability": "get_repo",
            },
            "result": {
                "run_id": "run-dlq",
                "tenant": "acme-eu",
                "connector": "github",
                "capability": "get_repo",
                "status": "terminal_error",
                "records": [],
                "error_type": "AuthError",
                "error_message": "github auth failed: HTTP 401",
                "attempts": 1,
            },
        }
    )

    assert updated is not None
    persisted = await repo.get_run(run.id)
    assert persisted is not None
    assert persisted.status == "failed"
    assert persisted.error_type == "AuthError"
    assert persisted.error_message == "github auth failed: HTTP 401"
    assert persisted.finished_at is not None


def test_subscribes_to_both_results_and_dlq_topics() -> None:
    repo = InMemoryRepository()
    consumer = RunResultsConsumer(
        repository=repo,
        bootstrap_servers="kafka:9092",
        group_id="test",
        connectors=["github", "aws-s3"],
    )
    assert set(consumer._topics) == {
        "cf.results.github",
        "cf.results.aws-s3",
        "cf.dlq.github",
        "cf.dlq.aws-s3",
    }


@pytest.mark.asyncio
async def test_unknown_run_id_is_ignored() -> None:
    repo = InMemoryRepository()
    await _seed_run(repo, external_run_id="run-known")

    result = await _consumer(repo).apply_result(
        {"run_id": "run-not-dispatched-here", "status": "ok"}
    )
    assert result is None


@pytest.mark.asyncio
async def test_missing_run_id_is_ignored() -> None:
    repo = InMemoryRepository()
    result = await _consumer(repo).apply_result({"status": "ok"})
    assert result is None


@pytest.mark.asyncio
async def test_completion_emits_lineage_keyed_by_console_run_id() -> None:
    # Seed a real instance so the consumer can name the dataset, plus a run
    # whose external id matches the incoming result.
    repo = InMemoryRepository()
    inst = await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id="dev",
            name="demo-orders",
            package_name="postgres-cdc",
            package_version="0.1.0",
        )
    )
    run = RunRecord(
        tenant_id="dev",
        instance_id=inst.id,
        capability="stream_changes",
        external_run_id="run-lin-1",
    )
    await repo.create_run(run)

    collector = LineageCollector()
    await _consumer(repo, collector).apply_result(
        {"run_id": "run-lin-1", "status": "ok", "records": [], "attempts": 1}
    )

    # Lineage is keyed by the CONSOLE run id (run.id), not the runtime id.
    events = await collector.events_for_run(run.id)
    assert [e.event_type for e in events] == ["COMPLETE"]
    outputs = {(o.namespace, o.name) for o in events[0].outputs}
    assert ("postgres-cdc", "demo-orders") in outputs
    # A failed run records an ABORT instead.
    assert await collector.events_for_run("run-lin-1") == []


def test_disabled_without_broker_or_connectors() -> None:
    repo = InMemoryRepository()
    assert _consumer(repo).enabled is False
    assert (
        RunResultsConsumer(
            repository=repo,
            bootstrap_servers="kafka:9092",
            group_id="test",
            connectors=["postgres-cdc"],
        ).enabled
        is True
    )

"""The ``connection.write`` sink — Pipeline plane, P4.

These tests care about the properties that make an *irreversible* sink safe,
because unlike the memory sink a mistake here cannot be re-run away:

* a write is only counted once its run actually reached ``succeeded``;
* nothing crosses a tenant boundary;
* an oversized batch is refused whole rather than applied in part;
* the write runs are leaves — they never carry the back-link that would make
  their own completion re-trigger the pipeline;
* a sink that asks to be gated is never silently run ungated.
"""

from __future__ import annotations

from typing import Any

import pytest
from control_plane_api.pipeline_mapping import MappingError, render_mapping
from control_plane_api.pipeline_sinks import (
    STATUS_FAILED,
    STATUS_OK,
    SinkContext,
    deliver_one,
    SinkResolver,
)
from control_plane_api.pipeline_write import (
    MAX_WRITES_CEILING,
    ConnectionWriteDeliverer,
    WriteConfigError,
)
from control_plane_api.records import (
    ConnectorInstanceRecord,
    PipelineRecord,
    RunRecord,
)
from control_plane_api.repository import InMemoryRepository

TENANT = "acme-eu"


async def _noop_sleep(_seconds: float) -> None:
    """Never actually wait: every test drives completion deterministically."""


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository()


async def _target(repo: InMemoryRepository, *, tenant: str = TENANT) -> Any:
    return await repo.create_connector_instance(
        ConnectorInstanceRecord(
            tenant_id=tenant,
            name="acme-slack",
            package_name="slack",
            package_version="1.0.0",
            default_capability="post_message",
        )
    )


def _ctx(
    *,
    config: dict[str, Any],
    records: list[dict[str, Any]],
    tenant: str = TENANT,
) -> SinkContext:
    pipeline = PipelineRecord(
        tenant_id=tenant,
        name="incidents-to-slack",
        display_name="Incidents to Slack",
        trigger={"type": "event"},
        source={"connection_id": "src", "capability": "list_incidents"},
        steps=[],
        sinks=[{"sink_type": "connection.write", "config": config}],
    )
    return SinkContext(
        config=config,
        records=records,
        pipeline=pipeline,
        source_run=RunRecord(
            tenant_id=tenant,
            instance_id="src",
            capability="list_incidents",
            input={},
            status="succeeded",
            records=records,
        ),
    )


def _deliverer(
    repo: InMemoryRepository,
    *,
    outcome: str = "succeeded",
    **kwargs: Any,
) -> tuple[ConnectionWriteDeliverer, list[dict[str, Any]]]:
    """A deliverer whose dispatch immediately completes each run.

    Stands in for the runtime plane plus the results consumer: the real chain
    is northbound-rest → Kafka → worker → ``cf.results.*`` → consumer →
    ``update_run``, and the only part this sink depends on is that the run
    eventually goes terminal in the store.
    """

    dispatched: list[dict[str, Any]] = []

    async def dispatch(
        connection: str, capability: str, payload: dict[str, Any], key: str
    ) -> str:
        dispatched.append(
            {
                "connection": connection,
                "capability": capability,
                "input": payload,
                "idempotency_key": key,
            }
        )
        # Complete the pending write run, as the results consumer would. Writes
        # are sequential, so at most one is outstanding at a time.
        rows, _cursor = await repo.list_runs(
            tenant_id=TENANT, status="pending", limit=100
        )
        for candidate in rows:
            await repo.update_run(
                candidate.model_copy(
                    update={
                        "status": outcome,
                        "error_message": None if outcome == "succeeded" else "boom",
                    }
                )
            )
            break
        return f"ext-{key[:8]}"

    return (
        ConnectionWriteDeliverer(
            repository=repo, dispatch=dispatch, sleep=_noop_sleep, **kwargs
        ),
        dispatched,
    )


@pytest.mark.asyncio
async def test_writes_one_run_per_record_with_mapped_input(
    repo: InMemoryRepository,
) -> None:
    """The mapping is applied per record — that is what makes it per-write."""

    target = await _target(repo)
    deliverer, dispatched = _deliverer(repo)
    ctx = _ctx(
        config={
            "connection_id": target.id,
            "capability": "post_message",
            "map": {"channel": "#incidents", "text": "{{short_description}}"},
        },
        records=[{"short_description": "Disk full"}, {"short_description": "CPU hot"}],
    )

    result = await deliverer.deliver(ctx)

    assert result.count == 2
    assert len(result.run_ids) == 2
    assert [d["input"] for d in dispatched] == [
        {"channel": "#incidents", "text": "Disk full"},
        {"channel": "#incidents", "text": "CPU hot"},
    ]
    assert {d["capability"] for d in dispatched} == {"post_message"}
    assert {d["connection"] for d in dispatched} == {"acme-slack"}


@pytest.mark.asyncio
async def test_write_runs_are_leaves(repo: InMemoryRepository) -> None:
    """No ``pipeline_run_id`` on a write run, or fan-out would recurse.

    The back-link is precisely the signal ``apply_fan_out`` uses to decide a
    completed run should be fanned out. If a write run carried it, the write's
    own completion would re-run the pipeline's sinks and write again.
    """

    target = await _target(repo)
    deliverer, _ = _deliverer(repo)
    await deliverer.deliver(
        _ctx(
            config={"connection_id": target.id, "capability": "post_message"},
            records=[{"text": "hi"}],
        )
    )

    runs, _ = await repo.list_runs(tenant_id=TENANT, limit=10)
    assert runs, "the write should have created a run"
    assert all(r.pipeline_run_id is None for r in runs)


@pytest.mark.asyncio
async def test_idempotency_key_is_stable_across_replays(
    repo: InMemoryRepository,
) -> None:
    """A replayed source run must converge on one write, not two."""

    target = await _target(repo)
    config = {"connection_id": target.id, "capability": "post_message"}
    records = [{"text": "a"}, {"text": "b"}]
    ctx = _ctx(config=config, records=records)

    first_deliverer, first = _deliverer(repo)
    await first_deliverer.deliver(ctx)
    second_deliverer, second = _deliverer(repo)
    await second_deliverer.deliver(ctx)  # same source run ⇒ same keys

    assert [d["idempotency_key"] for d in first] == [
        d["idempotency_key"] for d in second
    ]
    # ...and distinct per record, so two records are never collapsed into one.
    assert len({d["idempotency_key"] for d in first}) == 2


@pytest.mark.asyncio
async def test_failed_target_run_is_a_partial_not_a_success(
    repo: InMemoryRepository,
) -> None:
    """Dispatch succeeding is not the write succeeding."""

    target = await _target(repo)
    deliverer, _ = _deliverer(repo, outcome="failed")
    outcome = await deliver_one(
        {
            "sink_type": "connection.write",
            "config": {"connection_id": target.id, "capability": "post_message"},
        },
        records=[{"text": "a"}],
        pipeline=_ctx(config={}, records=[]).pipeline,
        source_run=_ctx(config={}, records=[{"text": "a"}]).source_run,
        resolver=SinkResolver({"connection.write": deliverer}),
    )

    assert outcome.status == STATUS_FAILED
    assert outcome.count == 0
    assert "failed" in (outcome.error or "")
    assert outcome.run_ids, "the attempted run id is the audit trail"


@pytest.mark.asyncio
async def test_unconfirmed_write_is_reported_not_counted(
    repo: InMemoryRepository,
) -> None:
    """A run that never goes terminal is a failure carrying its run id."""

    target = await _target(repo)

    async def dispatch(*_args: Any) -> str:
        return "ext-never-finishes"  # leaves the run pending forever

    deliverer = ConnectionWriteDeliverer(
        repository=repo,
        dispatch=dispatch,
        sleep=_noop_sleep,
        poll_timeout=0.2,
        poll_interval=0.1,
    )
    with pytest.raises(Exception) as excinfo:
        await deliverer.deliver(
            _ctx(
                config={"connection_id": target.id, "capability": "post_message"},
                records=[{"text": "a"}],
            )
        )
    assert "not confirmed" in str(excinfo.value)


@pytest.mark.asyncio
async def test_cross_tenant_target_is_refused(repo: InMemoryRepository) -> None:
    """A pipeline must never be a route into another tenant's system."""

    other = await _target(repo, tenant="globex-us")
    deliverer, dispatched = _deliverer(repo)

    with pytest.raises(WriteConfigError, match="another tenant"):
        await deliverer.deliver(
            _ctx(
                config={"connection_id": other.id, "capability": "post_message"},
                records=[{"text": "a"}],
            )
        )
    assert not dispatched, "nothing may be dispatched cross-tenant"


@pytest.mark.asyncio
async def test_oversized_batch_fails_closed(repo: InMemoryRepository) -> None:
    """Refuse the batch rather than write an arbitrary prefix of it."""

    target = await _target(repo)
    deliverer, dispatched = _deliverer(repo, max_writes=2)

    with pytest.raises(WriteConfigError, match="max_writes"):
        await deliverer.deliver(
            _ctx(
                config={"connection_id": target.id, "capability": "post_message"},
                records=[{"text": str(i)} for i in range(3)],
            )
        )
    assert not dispatched, "a refused batch writes nothing at all"


@pytest.mark.asyncio
async def test_sink_max_writes_cannot_exceed_the_ceiling(
    repo: InMemoryRepository,
) -> None:
    """Config can raise the cap deliberately, but not without bound."""

    target = await _target(repo)
    deliverer, _ = _deliverer(repo)
    assert (
        deliverer._resolve_limit(
            {"connection_id": target.id, "max_writes": 10_000}
        )
        == MAX_WRITES_CEILING
    )


@pytest.mark.asyncio
async def test_gated_sink_refuses_when_no_gateway_is_configured(
    repo: InMemoryRepository,
) -> None:
    """``require_approval`` must never degrade into "run it anyway"."""

    target = await _target(repo)
    deliverer, dispatched = _deliverer(repo)  # approvals=None

    with pytest.raises(WriteConfigError, match="requires approval"):
        await deliverer.deliver(
            _ctx(
                config={
                    "connection_id": target.id,
                    "capability": "post_message",
                    "require_approval": True,
                },
                records=[{"text": "a"}],
            )
        )
    assert not dispatched


@pytest.mark.asyncio
async def test_missing_capability_or_connection_is_a_config_error(
    repo: InMemoryRepository,
) -> None:
    deliverer, _ = _deliverer(repo)
    for config in ({"capability": "post_message"}, {"connection_id": "x"}):
        with pytest.raises(WriteConfigError, match="requires both"):
            await deliverer.deliver(_ctx(config=config, records=[{"a": 1}]))


@pytest.mark.asyncio
async def test_one_bad_record_does_not_block_the_batch(
    repo: InMemoryRepository,
) -> None:
    """A mapping failure is per-record and deterministic — skip, don't abort.

    Reported as a partial so the successful writes stay counted while the gap
    remains visible.
    """

    target = await _target(repo)
    deliverer, dispatched = _deliverer(repo)

    with pytest.raises(Exception) as excinfo:
        await deliverer.deliver(
            _ctx(
                config={
                    "connection_id": target.id,
                    "capability": "post_message",
                    "map": {"text": "{{short_description}}"},
                },
                records=[
                    {"short_description": "ok"},
                    {"wrong_field": "boom"},
                    {"short_description": "also ok"},
                ],
            )
        )

    assert "2/3 written" in str(excinfo.value)
    assert len(dispatched) == 2


@pytest.mark.asyncio
async def test_empty_mapping_passes_the_record_through(
    repo: InMemoryRepository,
) -> None:
    """The sensible default when source and target shapes already agree."""

    target = await _target(repo)
    deliverer, dispatched = _deliverer(repo)
    await deliverer.deliver(
        _ctx(
            config={"connection_id": target.id, "capability": "post_message"},
            records=[{"channel": "#ops", "text": "verbatim"}],
        )
    )
    assert dispatched[0]["input"] == {"channel": "#ops", "text": "verbatim"}


@pytest.mark.asyncio
async def test_successful_delivery_records_run_ids_on_the_outcome(
    repo: InMemoryRepository,
) -> None:
    """"What did this pipeline change?" has to have a durable answer."""

    target = await _target(repo)
    deliverer, _ = _deliverer(repo)
    ctx = _ctx(
        config={"connection_id": target.id, "capability": "post_message"},
        records=[{"text": "a"}],
    )
    outcome = await deliver_one(
        {"sink_type": "connection.write", "config": ctx.config},
        records=ctx.records,
        pipeline=ctx.pipeline,
        source_run=ctx.source_run,
        resolver=SinkResolver({"connection.write": deliverer}),
    )
    assert outcome.status == STATUS_OK
    assert outcome.count == 1
    assert len(outcome.run_ids) == 1
    assert outcome.as_dict()["run_ids"] == list(outcome.run_ids)


def test_mapping_preserves_types_and_rejects_typos() -> None:
    """Both properties the write path depends on, in one place.

    Types matter because a stringified integer is rejected (or silently
    coerced) by a vendor API; a rejected typo matters because the alternative
    is posting an empty message.
    """

    record = {"size": 17320, "ok": True, "desc": "Disk full"}
    assert render_mapping({"n": "{{size}}", "b": "{{ok}}"}, record) == {
        "n": 17320,
        "b": True,
    }
    assert render_mapping({"s": "size is {{size}}"}, record) == {"s": "size is 17320"}
    with pytest.raises(MappingError):
        render_mapping({"s": "{{nope}}"}, record)

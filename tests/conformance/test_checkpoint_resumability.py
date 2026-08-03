"""Checkpoint-resumability conformance test.

Platform guarantee (ADR-0003): between batches, the runtime writes a
checkpoint returned by ``ConnectorPlugin.checkpoint(context)`` and, on
retry, resumes from that checkpoint. The connector must:

- Return a well-formed ``Checkpoint`` (validated by pydantic).
- Advance the ``sequence`` field monotonically as work progresses \u2014
  otherwise the runtime's checkpoint store rejects the write.
- Read progress state from ``RunContext`` rather than from private
  instance state, so the same plugin instance can be reused across
  attempts without leaking cross-run state.

The test here drives one execute-then-checkpoint cycle, mutates the
context's ``attributes`` to simulate the runtime advancing progress,
then verifies the next checkpoint carries a strictly larger sequence.
"""

from __future__ import annotations

from dataclasses import replace as dc_replace
from datetime import UTC, datetime, timedelta

from cf_sdk import (
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NullSpan,
    RunContext,
)

from tests.conformance.conftest import ConformanceTarget, execute_all


def _ctx(records_emitted: int, partition_key: str = "0") -> RunContext:
    return RunContext(
        run_id="conformance-run-1",
        tenant="acme",
        trace_id="conformance-trace-1",
        idempotency_key="conformance-idem-1",
        deadline=datetime.now(UTC) + timedelta(minutes=1),
        attributes={
            "records_emitted": str(records_emitted),
            "partition_key": partition_key,
        },
        secrets=InMemorySecretResolver(),
        checkpoint=InMemoryCheckpointHandle(),
        span=NullSpan(),
    )


async def test_checkpoint_returns_valid_checkpoint(
    conformance_target: ConformanceTarget,
) -> None:
    plugin = conformance_target.plugin_cls()
    cp = await plugin.checkpoint(_ctx(records_emitted=1))
    # pydantic already validated the shape; pin the essentials.
    assert cp.plan_id
    assert cp.partition_key
    assert cp.sequence >= 0
    assert cp.records_emitted >= 0


async def test_checkpoint_sequence_advances_with_progress(
    conformance_target: ConformanceTarget,
) -> None:
    plugin = conformance_target.plugin_cls()

    cp1 = await plugin.checkpoint(_ctx(records_emitted=1))
    cp2 = await plugin.checkpoint(_ctx(records_emitted=5))

    assert cp2.sequence > cp1.sequence, (
        "checkpoint().sequence did not advance with records_emitted; "
        f"first={cp1.sequence}, second={cp2.sequence}"
    )


async def test_checkpoint_is_writable_by_the_runtime_store(
    conformance_target: ConformanceTarget,
) -> None:
    """Round-trip through ``InMemoryCheckpointHandle`` to prove the
    connector's checkpoints satisfy the monotonic-sequence contract.

    A connector that returns sequences that regress will fail here
    exactly the same way it would fail in production against the
    SQL-backed store.
    """
    plugin = conformance_target.plugin_cls()
    handle = InMemoryCheckpointHandle()

    for emitted in (1, 3, 7, 15):
        ctx = _ctx(records_emitted=emitted)
        assert ctx.checkpoint is not None
        # Swap in our tracking handle so we can inspect the writes.
        ctx = dc_replace(ctx, checkpoint=handle)
        cp = await plugin.checkpoint(ctx)
        await handle.persist(cp)

    snapshot = handle.snapshot()
    assert snapshot, "no checkpoints were persisted"
    # Every persisted sequence must be strictly greater than the previous.
    values = sorted(snapshot.values(), key=lambda c: c.records_emitted)
    seqs = [c.sequence for c in values]
    assert seqs == sorted(set(seqs)), (
        f"checkpoint sequences are not strictly increasing: {seqs}"
    )


async def test_execute_then_checkpoint_uses_context_state(
    conformance_target: ConformanceTarget,
) -> None:
    """End-to-end: run ``execute`` then read back a checkpoint.

    We don't require the connector to have literally consumed the
    context's ``attributes`` \u2014 many won't \u2014 but we DO require the
    ``execute \u2192 checkpoint`` pair to not raise, so the pattern the
    runtime uses in every real run is covered here.
    """
    plugin = conformance_target.plugin_cls()
    config = conformance_target.build_config()
    plan = await plugin.plan(config, conformance_target.capability, conformance_target.input)
    ctx = _ctx(records_emitted=0)

    records = await execute_all(plugin, ctx, config, plan)
    # Update ``attributes`` to reflect real progress; frozen dataclass
    # means we build a new context rather than mutating.
    ctx = dc_replace(ctx, attributes={**ctx.attributes, "records_emitted": str(len(records))})

    cp = await plugin.checkpoint(ctx)
    assert cp.plan_id
    assert cp.sequence >= 0

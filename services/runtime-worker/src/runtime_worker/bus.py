"""In-memory bus and request/result envelopes.

The runtime worker consumes ``RunRequest`` messages from a ``Source``
and emits ``RunResult`` messages (successful runs) or DLQ entries
(terminal failures) to a ``Sink``. Slice 2.3 ships only the in-memory
implementation \u2014 real Kafka wiring lands in Slice 2.4 behind the same
Protocol so nothing above this line has to change.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from cf_core._base import CFModel
from pydantic import Field


class RunRequest(CFModel):
    """One unit of work for a connector, envelope over an ``ExecutionPlan``."""

    run_id: str = Field(..., min_length=1, max_length=128)
    tenant: str = Field(..., pattern=r"^[a-z0-9][a-z0-9\-]{0,62}[a-z0-9]$")
    connector: str = Field(..., pattern=r"^[a-z][a-z0-9_\-]{1,62}[a-z0-9]$")
    connector_version: str = Field(..., pattern=r"^\d+\.\d+\.\d+([-+].+)?$")
    capability: str = Field(..., min_length=1, max_length=64)

    # Connection identity + inputs. Keeping the config inline in Phase 2
    # is fine \u2014 in Phase 3 the northbound plane will pass a
    # ``connectionId`` and the worker will resolve it. Both shapes will
    # coexist.
    config_values: dict[str, Any] = Field(default_factory=dict)
    secret_refs: dict[str, str] = Field(default_factory=dict)
    input: dict[str, Any] = Field(default_factory=dict)

    idempotency_key: str = Field(..., min_length=1, max_length=256)
    trace_id: str = Field(..., min_length=1, max_length=64)
    deadline: datetime
    attempt: int = Field(default=1, ge=1)

    # Set by the scheduler when the request is emitted onto the bus.
    # Optional so pre-Phase-5 producers keep working; when present the
    # runtime records dispatch overhead (wall-clock from dispatch to
    # the moment the worker actually starts the connector call) for
    # the SLO ``cf_dispatch_overhead_seconds``.
    dispatched_at: datetime | None = None

    # Phase 9: precomputed inputs for the policy guard. Populated by
    # the northbound plane (which has the caller identity and the
    # capability metadata surfaced by cf-core). Absent => guard is
    # skipped, which is the correct behaviour for pre-Phase-9
    # producers.
    guard_inputs: dict[str, Any] | None = None

    # Who asked for this run, as the verified principal the northbound
    # plane saw. Carried in its own field rather than folded into
    # ``guard_inputs`` because that dict must deserialise into a complete
    # ``cf_sdk.GuardInputs`` (which has no ``subject`` and several required
    # fields), so a partial one would break the guard the moment it is
    # wired. Absent on internally-originated runs — a scheduled pipeline
    # tick, a retry re-enqueue — where there is no caller to name.
    principal: str | None = Field(default=None, min_length=1, max_length=256)

    # Phase 11: gate requirement. Absent => no human approval / JIT
    # step (i.e. Gate.AUTO or Gate.POLICY, both handled entirely by
    # the policy plane). Present => shape matches ``GateRequirement``
    # (gate, sod_tags, max_run_duration_seconds, jit_secret_ref).
    gate_requirement: dict[str, Any] | None = None

    # Phase 11: dry-run mode. When True and the resolved capability
    # declares ``dryRunSupported``, the runtime worker executes
    # validate + plan and returns the plan as-is, skipping
    # ``execute``. Enforced by the worker so a plugin cannot smuggle
    # side-effects through in dry-run mode.
    dry_run: bool = False

    # Phase 11: whether the capability declares the ``dryRunSupported``
    # hint. The northbound plane pins this from the resolved
    # capability metadata so the worker does not need to load the
    # capability spec to enforce the rule. Absent (False) with
    # ``dry_run=True`` is a producer bug and the worker fails closed.
    dry_run_supported: bool = False

    # Phase 12: residency-pinned pool the scheduler has selected for
    # this run. Populated by ``SchedulerService.submit`` after
    # consulting the ``PoolSelector`` against the connector's
    # ``ResidencyPolicy``. The runtime plane forwards it as a
    # Kubernetes node-selector when it dispatches the worker pod.
    # Absent => "any pool", matching an empty ``egress_pools``.
    target_pool: str | None = None

    # A-P0 (production hardening): whether the resolved capability is a
    # bulk / streaming capability (``CapabilityMode.STREAM`` or the
    # ``streaming`` trait). The producer pins this from capability
    # metadata so the worker does not need to load the spec. When True
    # the ``:execute`` path REFUSES the run — bulk output must flow
    # through the streaming ingestion pipeline, never buffered into a
    # single ``RunResult`` (which would OOM the worker and exceed the
    # Kafka message limit at TB scale). See
    # ``docs/planning/production_implementation.md`` §A-P0. Absent (False)
    # preserves pre-hardening behaviour for bounded read/tool runs.
    bulk: bool = False

    # A-P5 (partition fan-out): when set, this run is PINNED to exactly one
    # ``ExecutionPlan`` partition, identified by ``PlanPartition.key``. The
    # executor re-plans (partitions must be stable across retries), filters the
    # plan down to this single partition, and executes only it. A run WITHOUT a
    # ``partition_key`` whose plan yields >1 partition is a *coordinator*: the
    # executor emits one pinned child run per partition onto ``cf.runs.*`` and
    # does not execute itself, so partitions parallelise across worker replicas
    # while ``plan()`` stays next to the plugin + resolved config. Absent (None)
    # preserves pre-A-P5 behaviour: a single-partition plan runs whole in one
    # run. See ``docs/planning/production_implementation.md`` §A-P5.
    partition_key: str | None = Field(default=None, min_length=1, max_length=256)

    # A-P5: set on a fanned-out child to its coordinator's ``run_id`` so the
    # child's run record correlates back to the run the user dispatched. Absent
    # on a coordinator / non-fanned run.
    parent_run_id: str | None = Field(default=None, min_length=1, max_length=128)

    # The connection this run was dispatched against. The runtime plane
    # itself does not need it — config and secrets are already resolved
    # inline above — but the northbound event plane does: it is half of
    # ``EventEnvelope.partition_key``, which is what gives tenants a
    # total order per connection. Optional so messages produced before
    # this field existed still decode.
    connection_id: str | None = Field(default=None, min_length=1, max_length=128)


class RunResult(CFModel):
    """The outcome of executing one ``RunRequest``.

    ``records`` carries emitted records for capabilities that fit in a
    single response. Streaming capabilities will (Slice 2.4) publish
    incrementally to Kafka topics instead.
    """

    run_id: str
    tenant: str
    connector: str
    capability: str
    status: str = Field(..., pattern=r"^(ok|retryable_error|terminal_error)$")
    records: list[dict[str, Any]] = Field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None
    attempts: int = Field(default=1, ge=1)

    # Echoed from the originating ``RunRequest`` so a consumer of
    # ``cf.results.*`` can attribute the outcome to a connection without
    # joining back to the request. See ``RunRequest.connection_id``.
    connection_id: str | None = Field(default=None, min_length=1, max_length=128)


# ---------------------------------------------------------------------------
# Source / Sink protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class Source(Protocol):
    """Where ``RunRequest`` messages come from."""

    def stream(self) -> AsyncIterator[RunRequest]:  # pragma: no cover - protocol
        """Async iterator of pending run requests. Must terminate on ``close()``."""
        ...

    async def close(self) -> None:  # pragma: no cover - protocol
        ...


@runtime_checkable
class Sink(Protocol):
    """Where ``RunResult`` messages and DLQ entries go."""

    async def emit_result(self, result: RunResult) -> None:  # pragma: no cover - protocol
        ...

    async def emit_dlq(self, request: RunRequest, result: RunResult) -> None:  # pragma: no cover
        ...

    async def close(self) -> None:  # pragma: no cover - protocol
        ...


@runtime_checkable
class ChildDispatcher(Protocol):
    """Where the executor re-enqueues fanned-out partition child runs (A-P5).

    Publishes a ``RunRequest`` back onto the runs stream (``cf.runs.*`` in
    production) so a partition child is picked up by any worker replica — the
    same transport the scheduler uses. Kept separate from :class:`Sink` (which
    only carries results/DLQ) so a worker without fan-out wiring simply never
    receives one.
    """

    async def dispatch(self, request: RunRequest) -> None:  # pragma: no cover - protocol
        ...


# ---------------------------------------------------------------------------
# In-memory implementation (Slice 2.3; used for tests + local runs)
# ---------------------------------------------------------------------------


class InMemoryBus:
    """A fake bus that satisfies both ``Source`` and ``Sink``.

    Wire the same instance into a ``Worker`` for both roles when you
    want to end-to-end a run in a single process; wire two instances
    when you want producer/consumer isolation (mirrors the Kafka setup
    where cf.runs.* and cf.results.* are separate topics).

    All lists are exposed for test assertions.
    """

    def __init__(self) -> None:
        self._requests: asyncio.Queue[RunRequest | None] = asyncio.Queue()
        self.results: list[RunResult] = []
        self.dlq: list[tuple[RunRequest, RunResult]] = []
        self._closed = False

    # -- Source side ---------------------------------------------------

    async def submit(self, request: RunRequest) -> None:
        """Enqueue a request. Called by tests / the scheduler."""
        if self._closed:
            raise RuntimeError("bus is closed")
        await self._requests.put(request)

    async def dispatch(self, request: RunRequest) -> None:
        """A-P5 :class:`ChildDispatcher` — re-enqueue a partition child run.

        In a single process the fanned-out children loop straight back into the
        same worker's queue, so an in-memory end-to-end run exercises the whole
        coordinator → child path without a broker.
        """
        await self.submit(request)

    async def stream(self) -> AsyncIterator[RunRequest]:
        while True:
            item = await self._requests.get()
            if item is None:
                return
            yield item

    # -- Sink side -----------------------------------------------------

    async def emit_result(self, result: RunResult) -> None:
        self.results.append(result)

    async def emit_dlq(self, request: RunRequest, result: RunResult) -> None:
        self.dlq.append((request, result))

    # -- Lifecycle -----------------------------------------------------

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # Poison the queue so any active ``stream()`` iterator terminates.
        await self._requests.put(None)


__all__ = [
    "ChildDispatcher",
    "InMemoryBus",
    "RunRequest",
    "RunResult",
    "Sink",
    "Source",
]

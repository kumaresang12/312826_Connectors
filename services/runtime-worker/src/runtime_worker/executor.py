"""Executor \u2014 runs one connector plugin against one ``RunRequest``.

The executor is the smallest cohesive unit of the runtime plane and
does exactly one job: for a given request, walk the plugin through
``validate \u2192 plan \u2192 execute \u2192 checkpoint``, honouring the SDK's
error taxonomy:

- ``RetryableError`` \u2192 mark result as ``retryable_error``; the
  caller (``Worker``) decides whether to re-enqueue.
- ``TerminalError`` (or anything unrecognised) \u2192 mark as
  ``terminal_error`` and hand off to the DLQ path.
- Anything else \u2192 ``ok`` with the emitted records.

The executor never spawns tasks and never touches the bus \u2014 that's
the ``Worker``'s job. Keeping this split means the executor is trivial
to unit-test with a fake plugin and no I/O.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from hashlib import sha256

from cf_auth import BrokeredCredential
from cf_core import ConnectionConfig, ExecutionPlan, PlanPartition, SecretRef
from cf_sdk import (
    CheckpointHandle,
    ConnectorPlugin,
    GuardInputs,
    InMemoryCheckpointHandle,
    InMemorySecretResolver,
    NullSpan,
    PolicyGuard,
    RetryableError,
    RunContext,
    SecretResolver,
    Span,
    TerminalError,
)
from cf_telemetry import DISPATCH_OVERHEAD, RUN_OUTCOMES, VAULT_MINT_FAILURES

from runtime_worker.bus import ChildDispatcher, RunRequest, RunResult
from runtime_worker.gate import GateOutcome, GateRequirement, GateResolver

_SERVICE = "runtime-worker"

log = logging.getLogger(__name__)

# A-P5: safety ceiling on how many partition children one coordinator run may
# fan out. A plan that exceeds this is almost certainly a planning bug (e.g. a
# per-row partition), and unbounded fan-out would flood ``cf.runs.*``; fail the
# coordinator loudly instead. Tunable via ``Executor(max_fan_out=...)``.
DEFAULT_MAX_FAN_OUT = 10_000

# ---------------------------------------------------------------------------
# A-P0 (production hardening): bounded buffering on the :execute path.
#
# The :execute path materialises every emitted record into memory before
# publishing a single RunResult. That is safe only for *bounded* reads
# (a page of issues, one object, one incident). These caps are the
# producer-independent safety net that fails a run LOUDLY — with a clear
# "route through the streaming/ingestion path" message — long before it
# can OOM the worker or exceed the Kafka message limit. The explicit
# ``RunRequest.bulk`` guardrail is the contractual sibling; the caps
# catch a "bounded" capability that misbehaves at runtime.
# ---------------------------------------------------------------------------

DEFAULT_MAX_RESULT_RECORDS = 100_000
DEFAULT_MAX_RESULT_BYTES = 4 * 1024 * 1024  # 4 MiB


def _seconds_until(deadline: datetime) -> float:
    """Return seconds remaining until ``deadline`` (negative if past)."""
    aware = deadline if deadline.tzinfo else deadline.replace(tzinfo=UTC)
    return (aware - datetime.now(UTC)).total_seconds()


def _approx_record_bytes(record: object) -> int:
    """Cheap size proxy for a single emitted record.

    Uses ``len(str(record))`` deliberately — this is a guard estimate,
    not an exact wire size. It is O(size) but only paid per record, and
    the record-count cap trips first for pathological cardinalities, so
    the overhead is bounded.
    """
    try:
        return len(str(record))
    except Exception:  # pragma: no cover - str() on a dict does not raise
        return 0


# ---------------------------------------------------------------------------
# Anti-token-passthrough (Phase 10)
#
# The runtime plane MUST NOT forward an inbound Keycloak / IdP token to
# a downstream call. Every downstream credential is broker-minted per
# run. This guard is defence in depth: the northbound MCP server
# already strips ``Authorization``-shaped fields on the way in
# (Phase 8), and the control plane's SecretRef URI regex refuses
# non-``vault://`` values (Phase 1). If either regresses, this catches
# it at the last moment before we touch the plugin.
# ---------------------------------------------------------------------------

_BEARER_PREFIXES: tuple[str, ...] = (
    "bearer ",
    "basic ",
    "eyj",  # first three chars of a base64-encoded JWT header (``{"alg":...``).
)


def _looks_like_forwarded_token(value: object) -> bool:
    """Return True if ``value`` smells like an inbound Authorization header."""
    if not isinstance(value, str):
        return False
    if len(value) < 8:
        return False
    lowered = value.lower()
    return any(lowered.startswith(prefix) for prefix in _BEARER_PREFIXES)


class TokenPassthroughError(Exception):
    """Raised when the executor detects a forwarded caller token.

    Treated as a terminal error so the DLQ captures the offending run
    and the audit log records the passthrough attempt. The reason
    code (``token_passthrough``) is also reported on the
    ``cf_vault_mint_failures_total`` counter under a synthetic
    ``passthrough`` profile so a single alert catches both broker
    mint failures and passthrough attempts.
    """

    reason_code = "token_passthrough"


def _scrub_for_passthrough(request: RunRequest) -> None:
    """Raise :class:`TokenPassthroughError` if the request carries a bearer.

    Scans both ``config_values`` (which SHOULD never contain secrets)
    and ``secret_refs`` (which MUST hold only ``vault://`` URIs). Any
    ``Authorization``-looking value in either bucket is a bug upstream
    and we fail closed.
    """
    for key, value in request.config_values.items():
        if _looks_like_forwarded_token(value):
            raise TokenPassthroughError(
                f"config_values[{key!r}] looks like a forwarded auth token; "
                "credentials must flow through the broker"
            )
    for key, value in request.secret_refs.items():
        # secret_refs already validated as vault://... by pydantic,
        # but guard against a future contract regression.
        if not isinstance(value, str) or not value.startswith("vault://"):
            raise TokenPassthroughError(
                f"secret_refs[{key!r}] is not a vault:// URI; refusing to run"
            )


class Executor:
    """Drives a single plugin instance through one run.

    Optional constructor arguments allow injecting a shared secret
    resolver, checkpoint handle, and span factory. Slice 2.3 defaults
    to in-memory implementations; Slices 2.5/2.6 wire the SQL-backed
    checkpoint store and Vault resolver in without changing this class.
    """

    __slots__ = (
        "_checkpoints",
        "_child_dispatcher",
        "_gate",
        "_guard",
        "_make_span",
        "_max_bytes",
        "_max_fan_out",
        "_max_records",
        "_secrets",
    )

    def __init__(
        self,
        *,
        secrets: SecretResolver | None = None,
        checkpoints: CheckpointHandle | None = None,
        make_span: type[Span] | None = None,
        guard: PolicyGuard | None = None,
        gate: GateResolver | None = None,
        max_result_records: int = DEFAULT_MAX_RESULT_RECORDS,
        max_result_bytes: int = DEFAULT_MAX_RESULT_BYTES,
        child_dispatcher: ChildDispatcher | None = None,
        max_fan_out: int = DEFAULT_MAX_FAN_OUT,
    ) -> None:
        self._secrets: SecretResolver = secrets or InMemorySecretResolver()
        self._checkpoints: CheckpointHandle = checkpoints or InMemoryCheckpointHandle()
        # A-P5: when wired, a coordinator run whose plan has >1 partition fans
        # out one pinned child per partition through this dispatcher instead of
        # executing the whole plan in one run. ``None`` (the default) disables
        # fan-out entirely — the plan runs whole, preserving pre-A-P5 behaviour.
        self._child_dispatcher: ChildDispatcher | None = child_dispatcher
        self._max_fan_out = max_fan_out
        # A-P0: bounded buffering on the :execute path (see module docstring).
        self._max_records = max_result_records
        self._max_bytes = max_result_bytes
        # NullSpan is instantiated per-run so recorded attrs stay isolated.
        self._make_span: type[Span] = make_span or NullSpan
        # Phase 9: when a guard is wired we call `enforce` before every
        # run; deny raises `PolicyDenied` (a `TerminalError`) which flows
        # through the existing terminal-error path and audits itself.
        self._guard: PolicyGuard | None = guard
        # Phase 11: when a GateResolver is wired, Gate.HUMAN / Gate.JIT
        # runs block on a signed approval before validate/plan/execute.
        # Absent => Gate.HUMAN / Gate.JIT requests silently execute
        # (this preserves pre-Phase-11 test wiring; production wires
        # the resolver).
        self._gate: GateResolver | None = gate

    async def run_once(
        self,
        plugin: ConnectorPlugin,
        request: RunRequest,
    ) -> RunResult:
        """Execute one request against ``plugin`` and return the result.

        Never raises: any exception the plugin surfaces is converted
        into a ``RunResult`` with the appropriate status.

        SLIs recorded here (Phase 5.1):

        * ``cf_dispatch_overhead_seconds`` - wall-clock from the
          scheduler emitting the request (``request.dispatched_at``)
          to the moment we start executing. Only recorded when the
          producer populated ``dispatched_at``.
        * ``cf_run_outcomes_total`` - one increment per run with the
          bucket ``ok`` | ``error`` | ``external``. ``RetryableError``
          maps to ``external`` (rate-limits, upstream flakiness) so
          it is excluded from the run-success SLO burn-rate math.
        """
        config = self._make_config(request)
        context = self._make_context(request)

        # Dispatch overhead SLI: only recorded when the scheduler set it.
        if request.dispatched_at is not None:
            dispatched_at = request.dispatched_at
            if dispatched_at.tzinfo is None:
                dispatched_at = dispatched_at.replace(tzinfo=UTC)
            overhead = (datetime.now(UTC) - dispatched_at).total_seconds()
            # Guard against clock skew producing negative samples - they
            # would poison histogram_quantile downstream.
            if overhead >= 0.0:
                DISPATCH_OVERHEAD.labels(
                    _SERVICE, request.connector, request.capability
                ).observe(overhead)

        outcome: str  # ok | error | external
        gate_outcome: GateOutcome | None = None
        try:
            # Phase 10: refuse to run if the request carries a
            # forwarded caller token. Cheap check; runs before the
            # policy gate so passthrough attempts show up as their own
            # audit reason rather than a generic policy denial.
            try:
                _scrub_for_passthrough(request)
            except TokenPassthroughError as exc:
                VAULT_MINT_FAILURES.labels(
                    _SERVICE, "passthrough", exc.reason_code
                ).inc()
                raise TerminalError(str(exc)) from exc
            # Phase 9: policy gate before we touch the plugin. When the
            # guard isn't wired or the request predates the guard, this
            # is a no-op — preserving Phase 2..8 behaviour.
            if self._guard is not None and request.guard_inputs is not None:
                await self._guard.enforce(GuardInputs(**request.guard_inputs))
            # Phase 11: gate resolution. For Gate.HUMAN / Gate.JIT we
            # block the run here until a signed grant lands on the
            # bus. On grant we (optionally) inject a JIT-minted
            # credential into the context; on deny/timeout the
            # resolver raises PolicyDenied (a TerminalError) and the
            # existing terminal path handles it.
            if self._gate is not None and request.gate_requirement is not None:
                requirement = _build_gate_requirement(request.gate_requirement)
                requester_subject = _resolve_requester_subject(request)
                payload_digest = _canonical_payload_digest(request)
                gate_outcome = await self._gate.resolve(
                    request=request,
                    requirement=requirement,
                    requester_subject=requester_subject,
                    payload_digest=payload_digest,
                )
                if gate_outcome.credential is not None:
                    # Rebuild the context so the plugin sees a
                    # resolver whose ``resolve`` returns the leased
                    # credential for the JIT secret ref.
                    context = self._make_context(
                        request,
                        jit_credential=gate_outcome.credential,
                        jit_secret_ref=requirement.jit_secret_ref,
                    )
            await plugin.validate(config)
            plan = await plugin.plan(config, request.capability, request.input)
            # A-P5 partition pinning: a fanned-out child carries a
            # ``partition_key``; re-plan (partitions must be stable across
            # retries) and filter the plan down to that single partition so the
            # child executes exactly its slice. Applies to dry-run too.
            if request.partition_key is not None:
                plan = _pin_partition(plan, request.partition_key)

            if _should_fan_out(request, plan, self._child_dispatcher):
                # A-P5 coordinator: emit one pinned child per partition onto the
                # runs stream and return WITHOUT executing. Children parallelise
                # across worker replicas; this run just records the fan-out.
                outcome = "ok"
                result = await self._fan_out(request, plan)
            # Phase 11: dry-run short-circuit. When the request opts in
            # AND the capability declares ``dryRunSupported`` we return
            # the plan without calling ``execute``. Enforced here so a
            # plugin cannot smuggle side-effects past the flag. When
            # dry_run is requested but the capability does not support
            # it we refuse with a TerminalError -- fail-closed is the
            # safe default for privileged capabilities.
            elif request.dry_run:
                if not request.dry_run_supported:
                    raise TerminalError(
                        f"capability {request.capability!r} does not declare "
                        "the 'dryRunSupported' hint; refusing dry-run"
                    )
                outcome = "ok"
                result = RunResult(
                    run_id=request.run_id,
                    tenant=request.tenant,
                    connector=request.connector,
                    capability=request.capability,
                    connection_id=request.connection_id,
                    status="ok",
                    records=[_dry_run_report(request, plan)],
                    attempts=request.attempt,
                )
            else:
                records = await self._drive_execute(
                    plugin, context, config, plan, request
                )
                outcome = "ok"
                result = RunResult(
                    run_id=request.run_id,
                    tenant=request.tenant,
                    connector=request.connector,
                    capability=request.capability,
                    connection_id=request.connection_id,
                    status="ok",
                    records=records,
                    attempts=request.attempt,
                )
        except RetryableError as exc:
            log.info(
                "retryable error on run %s: %s: %s",
                request.run_id,
                type(exc).__name__,
                exc,
            )
            # Retryable == external (rate-limit or transient target); excluded
            # from the run-success SLO so external outages don't burn our budget.
            outcome = "external"
            result = RunResult(
                run_id=request.run_id,
                tenant=request.tenant,
                connector=request.connector,
                capability=request.capability,
                connection_id=request.connection_id,
                status="retryable_error",
                error_type=type(exc).__name__,
                error_message=str(exc),
                attempts=request.attempt,
            )
        except TerminalError as exc:
            log.warning(
                "terminal error on run %s: %s: %s",
                request.run_id,
                type(exc).__name__,
                exc,
            )
            outcome = "error"
            result = RunResult(
                run_id=request.run_id,
                tenant=request.tenant,
                connector=request.connector,
                capability=request.capability,
                connection_id=request.connection_id,
                status="terminal_error",
                error_type=type(exc).__name__,
                error_message=str(exc),
                attempts=request.attempt,
            )
        except Exception as exc:
            # Unknown exception \u2192 conservative: treat as terminal so the
            # DLQ captures the bug rather than looping.
            log.exception("unexpected error on run %s", request.run_id)
            outcome = "error"
            result = RunResult(
                run_id=request.run_id,
                tenant=request.tenant,
                connector=request.connector,
                capability=request.capability,
                connection_id=request.connection_id,
                status="terminal_error",
                error_type=type(exc).__name__,
                error_message=str(exc),
                attempts=request.attempt,
            )

        RUN_OUTCOMES.labels(
            _SERVICE, request.connector, request.capability, outcome
        ).inc()
        # Phase 11: revoke any JIT-minted credential regardless of
        # outcome. The resolver's ``revoke`` is best-effort and swallows
        # errors after logging so a broker hiccup never demotes a
        # successful run to failure.
        if (
            self._gate is not None
            and gate_outcome is not None
            and gate_outcome.credential is not None
        ):
            await self._gate.revoke(
                gate_outcome.credential,
                request_id=gate_outcome.request_id,
                tenant=request.tenant,
                run_id=request.run_id,
                connector=request.connector,
            )
        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _drive_execute(
        self,
        plugin: ConnectorPlugin,
        context: RunContext,
        config: ConnectionConfig,
        plan: ExecutionPlan,
        request: RunRequest,
    ) -> list[dict[str, object]]:
        """Run ``execute`` under the A-P0/A-P3 guarantees and collect records.

        - **A-P0 guardrail:** a bulk / streaming capability must NOT run on
          the buffering :execute path (its output belongs on the streaming
          ingestion pipeline). Refused as a ``TerminalError`` before any I/O.
        - **A-P3 deadline:** the run is bounded by its deadline so a hung
          upstream cannot pin a worker slot forever; a timeout is
          ``RetryableError`` (transient), not terminal.
        - **A-P0 bounded buffer:** the accumulated result is capped by record
          count and approximate byte size, failing loudly (``TerminalError``)
          before it can OOM the worker or exceed the Kafka message limit.

        Raised errors propagate to :meth:`run_once`'s taxonomy handlers.
        """
        if request.bulk:
            raise TerminalError(
                f"capability {request.capability!r} is declared bulk/streaming "
                "and must run through the streaming ingestion pipeline; the "
                ":execute path buffers the whole result set in memory and is "
                "unsafe at scale (see docs/planning/production_implementation.md \u00a7A-P0)."
            )
        remaining = _seconds_until(context.deadline)
        if remaining <= 0.0:
            raise RetryableError(
                f"run {request.run_id} deadline elapsed before execution began"
            )
        records: list[dict[str, object]] = []
        records_bytes = 0
        try:
            async with asyncio.timeout(remaining):
                async for record in plugin.execute(context, config, plan):
                    records.append(record)
                    records_bytes += _approx_record_bytes(record)
                    if len(records) > self._max_records:
                        raise TerminalError(
                            f"run {request.run_id} exceeded the buffered record "
                            f"cap ({self._max_records}); route this capability "
                            "through the streaming ingestion path "
                            "(docs/planning/production_implementation.md \u00a7A-P0)."
                        )
                    if records_bytes > self._max_bytes:
                        raise TerminalError(
                            f"run {request.run_id} exceeded the buffered "
                            f"result-size cap ({self._max_bytes} bytes); route "
                            "this capability through the streaming ingestion "
                            "path (docs/planning/production_implementation.md \u00a7A-P0)."
                        )
        except TimeoutError as exc:
            raise RetryableError(
                f"run {request.run_id} exceeded its deadline"
            ) from exc
        # Optional final checkpoint -- many plugins persist during
        # execute(); this gives the plugin a chance to publish a final
        # marker. Best-effort: a checkpoint hiccup must not fail a
        # successful run.
        try:
            cp = await plugin.checkpoint(context)
            if context.checkpoint is not None:
                await context.checkpoint.persist(cp)
        except Exception:
            log.debug("final checkpoint failed", exc_info=True)
        return records

    def _make_config(self, request: RunRequest) -> ConnectionConfig:
        return ConnectionConfig(
            connector=request.connector,
            connector_version=request.connector_version,
            tenant=request.tenant,
            values=dict(request.config_values),
            secret_refs={k: SecretRef(uri=v) for k, v in request.secret_refs.items()},
        )

    def _make_context(
        self,
        request: RunRequest,
        *,
        jit_credential: BrokeredCredential | None = None,
        jit_secret_ref: SecretRef | None = None,
    ) -> RunContext:
        resolver: SecretResolver = self._secrets
        if jit_credential is not None and jit_secret_ref is not None:
            # Wrap the base resolver: JIT ref resolves to the leased
            # credential's bearer/plaintext; anything else falls
            # through. Kept inline so we don't need a new module.
            resolver = _JITAwareResolver(
                inner=self._secrets,
                ref=jit_secret_ref,
                credential=jit_credential,
            )
        return RunContext(
            run_id=request.run_id,
            tenant=request.tenant,
            trace_id=request.trace_id,
            idempotency_key=request.idempotency_key,
            deadline=(
                request.deadline
                if request.deadline.tzinfo
                else request.deadline.replace(tzinfo=UTC)
            ),
            attempt=request.attempt,
            secrets=resolver,
            checkpoint=self._checkpoints,
            span=self._make_span(),
        )

    async def _fan_out(
        self, request: RunRequest, plan: ExecutionPlan
    ) -> RunResult:
        """Emit one pinned child run per plan partition; return a summary result.

        The coordinator does not execute — it dispatches ``len(partitions)``
        children (each pinned by ``partition_key``, carrying ``parent_run_id``)
        back onto the runs stream and returns an ``ok`` result whose single
        record describes the fan-out. Children are ordinary runs and are
        retried / checkpointed independently.
        """
        dispatcher = self._child_dispatcher
        assert dispatcher is not None  # guarded by _should_fan_out
        partitions = plan.partitions
        if len(partitions) > self._max_fan_out:
            raise TerminalError(
                f"plan for {request.connector}.{request.capability} has "
                f"{len(partitions)} partitions, exceeding the fan-out cap of "
                f"{self._max_fan_out}; refusing to flood the runs stream"
            )
        children: list[str] = []
        for partition in partitions:
            child = _child_request(request, partition)
            await dispatcher.dispatch(child)
            children.append(child.run_id)
        log.info(
            "fanned out run %s (%s.%s) into %d partition child run(s)",
            request.run_id,
            request.connector,
            request.capability,
            len(children),
        )
        return RunResult(
            run_id=request.run_id,
            tenant=request.tenant,
            connector=request.connector,
            capability=request.capability,
            connection_id=request.connection_id,
            status="ok",
            records=[
                {
                    "fan_out": True,
                    "capability": request.capability,
                    "partitions": len(children),
                    "children": children,
                }
            ],
            attempts=request.attempt,
        )


# ---------------------------------------------------------------------------
# Phase 11 helpers
# ---------------------------------------------------------------------------


def _build_gate_requirement(raw: dict[str, object]) -> GateRequirement:
    """Coerce the on-wire ``gate_requirement`` dict into a typed record.

    Wire shape mirrors :class:`GateRequirement`::

        {
          "gate": "jit",
          "sod_tags": ["orders.write"],
          "max_run_duration_seconds": 900,
          "jit_secret_ref": "vault://database/creds/sf-orders"
        }
    """
    from cf_core import Gate  # local import to avoid a cycle when SDK
                                # unfolds runtime deps in a stripped env

    raw_gate = raw.get("gate")
    if not isinstance(raw_gate, str):
        raise TerminalError("gate_requirement.gate must be a string")
    gate = Gate(raw_gate)
    sod_raw = raw.get("sod_tags", ())
    if not isinstance(sod_raw, (list, tuple)):
        raise TerminalError("gate_requirement.sod_tags must be a list")
    sod_tags = tuple(str(x) for x in sod_raw)
    max_dur_raw = raw.get("max_run_duration_seconds")
    max_dur = int(max_dur_raw) if isinstance(max_dur_raw, (int, float)) else None
    ref_raw = raw.get("jit_secret_ref")
    jit_ref = SecretRef(uri=str(ref_raw)) if isinstance(ref_raw, str) and ref_raw else None
    return GateRequirement(
        gate=gate,
        sod_tags=sod_tags,
        max_run_duration_seconds=max_dur,
        jit_secret_ref=jit_ref,
    )


def _resolve_requester_subject(request: RunRequest) -> str:
    """Extract the caller identity to forward to the approvals service.

    ``request.principal`` is the northbound plane's verified caller and is
    preferred. ``guard_inputs.subject`` is still read behind it so a
    producer that set only that keeps working, and an internally-originated
    run (a scheduled tick, a retry re-enqueue) falls back to a stable
    synthetic principal so the audit chain still names *something*.
    """
    if request.principal:
        return request.principal
    inputs = request.guard_inputs or {}
    subject = inputs.get("subject") if isinstance(inputs, dict) else None
    if isinstance(subject, str) and subject:
        return subject
    return f"system:runtime-worker:{request.tenant}"


def _canonical_payload_digest(request: RunRequest) -> str:
    """Return the hex sha256 the approver saw and the resumed run must match.

    Serialisation matches :func:`cf_approvals.hash_payload`'s
    contract: JSON with sorted keys, no whitespace.
    """
    import json

    canonical = json.dumps(
        request.input, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return sha256(canonical).hexdigest()


def _should_fan_out(
    request: RunRequest,
    plan: ExecutionPlan,
    dispatcher: ChildDispatcher | None,
) -> bool:
    """A coordinator (unpinned, non-dry-run) with a wired dispatcher and >1 partition.

    A pinned child (``partition_key`` set) never re-fans — that is the loop
    guard. Dry-run coordinators skip fan-out so the dry-run report can surface
    ``planned_partitions`` for the whole plan.
    """
    return (
        request.partition_key is None
        and not request.dry_run
        and dispatcher is not None
        and len(plan.partitions) > 1
    )


def _pin_partition(plan: ExecutionPlan, partition_key: str) -> ExecutionPlan:
    """Return ``plan`` narrowed to the single partition matching ``partition_key``.

    Raises :class:`TerminalError` if the key does not resolve to exactly one
    partition — the plan must be stable across retries (see
    :class:`~cf_core.plan.PlanPartition`) for pinning to be safe, so a miss is a
    non-retryable planning error, not a transient one.
    """
    matched = [p for p in plan.partitions if p.key == partition_key]
    if len(matched) != 1:
        raise TerminalError(
            f"partition_key {partition_key!r} resolved to {len(matched)} plan "
            "partitions (expected exactly 1); the connector's plan() must be "
            "stable across retries for partition fan-out"
        )
    return plan.model_copy(update={"partitions": (matched[0],)})


def _derive_child_id(prefix: str, partition_key: str, *, maxlen: int) -> str:
    """Build a deterministic, length-bounded id from a parent id + partition key.

    Prefers the readable ``{prefix}~p~{partition_key}`` form; when that would
    exceed ``maxlen`` (partition keys can be up to 256 chars, run_ids capped at
    128) it falls back to a stable hash of the key so the child id stays unique
    per partition and reproducible across coordinator retries.
    """
    candidate = f"{prefix}~p~{partition_key}"
    if len(candidate) <= maxlen:
        return candidate
    digest = sha256(partition_key.encode("utf-8")).hexdigest()[:16]
    head = prefix[: max(1, maxlen - len(digest) - 3)]
    return f"{head}~p~{digest}"


def _child_request(parent: RunRequest, partition: PlanPartition) -> RunRequest:
    """Derive a partition-pinned child ``RunRequest`` from its coordinator.

    Child ids are derived deterministically from the parent id + partition key
    so a coordinator retry re-emits the *same* children (idempotent fan-out)
    rather than forking new runs. ``attempt`` resets to 1 (the child's own retry
    budget) and ``dispatched_at`` is cleared so the child gets a fresh dispatch
    timestamp.
    """
    return parent.model_copy(
        update={
            "run_id": _derive_child_id(parent.run_id, partition.key, maxlen=128),
            "idempotency_key": _derive_child_id(
                parent.idempotency_key, partition.key, maxlen=256
            ),
            "partition_key": partition.key,
            "parent_run_id": parent.run_id,
            "attempt": 1,
            "dispatched_at": None,
        }
    )


def _dry_run_report(request: RunRequest, plan: object) -> dict[str, object]:
    """Return the single record a dry-run RunResult carries.

    Shape:

    * ``dry_run``          -- literal ``True`` so a consumer can filter
                              dry-run results from real ones without
                              inspecting the request.
    * ``capability``       -- copy for convenience; identical to
                              ``result.capability``.
    * ``plan``             -- the ExecutionPlan the plugin returned,
                              JSON-encoded via ``model_dump(mode='json')``
                              so the report round-trips through the
                              bus.
    * ``planned_partitions`` -- convenience count so a caller doesn't
                              have to walk the plan to answer 'is this
                              expensive?'.

    Executed BEFORE ``plugin.execute`` is called, so a bug in the
    plugin cannot produce side effects that leak into the dry-run
    result.
    """
    # ExecutionPlan is a Pydantic CFModel; fall back to str() for
    # anything unexpected so the report never raises.
    try:
        plan_dump = plan.model_dump(mode="json")  # type: ignore[attr-defined]
    except AttributeError:
        plan_dump = str(plan)
    planned_partitions = 0
    partitions = getattr(plan, "partitions", None)
    if partitions is not None:
        try:
            planned_partitions = len(partitions)
        except TypeError:
            planned_partitions = 0
    return {
        "dry_run": True,
        "capability": request.capability,
        "plan": plan_dump,
        "planned_partitions": planned_partitions,
    }


def _bearer_string(credential: BrokeredCredential) -> str:
    """Return a plaintext string a plugin can consume.

    ``BrokeredCredential.as_bearer`` is a property that yields the raw
    token for ``bearer_token`` / ``api_key`` kinds and raises for the
    structured kinds (``aws_sts`` / ``database_dsn`` / ``pki_cert``).
    For the structured kinds we fall back to a canonical JSON of
    ``value`` so a plugin that expects a compound payload still gets
    it. Bound at construction time in :class:`_JITAwareResolver` so
    ``resolve`` itself never raises.
    """
    try:
        return credential.as_bearer
    except TypeError:
        import json as _json

        return _json.dumps(credential.value, sort_keys=True)


class _JITAwareResolver:
    """Wraps a :class:`SecretResolver` so a specific ref hits the JIT cred.

    Any resolve call whose ``ref.uri`` matches ``self._ref.uri`` returns
    the leased credential's bearer/plaintext; every other ref is passed
    through to the inner resolver so pre-Phase-11 secrets keep working.
    """

    __slots__ = ("_bearer", "_inner", "_ref_uri")

    def __init__(
        self,
        *,
        inner: SecretResolver,
        ref: SecretRef,
        credential: BrokeredCredential,
    ) -> None:
        self._inner = inner
        self._ref_uri = ref.uri
        # ``BrokeredCredential.as_bearer`` returns the ready-to-use
        # string form (token for oauth2 / api_key; username:password
        # for dynamic db creds).
        self._bearer = _bearer_string(credential)

    async def resolve(self, ref: SecretRef) -> str:
        if ref.uri == self._ref_uri:
            return self._bearer
        return await self._inner.resolve(ref)


__all__ = ["Executor", "TokenPassthroughError"]
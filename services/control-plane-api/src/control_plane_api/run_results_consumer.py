"""Bridge ``cf.results.{connector}`` completions back into the runs table.

The control plane records a ``RunRecord`` as ``pending`` on ``:execute``
and forwards the action to the runtime plane, which mints its own
``run_id`` and (after the worker runs the connector) publishes a
``RunResult`` to Kafka topic ``cf.results.{connector}``. Nothing else
consumes that topic, so the console-facing run would otherwise sit at
``pending`` forever.

This module runs a small background Kafka consumer that:

1. subscribes to ``cf.results.{connector}`` **and** ``cf.dlq.{connector}``
   for each configured connector,
2. correlates each result to the originating ``RunRecord`` via
   ``external_run_id`` (the runtime ``run_id`` persisted at dispatch),
3. maps the runtime status vocabulary
   (``ok`` / ``retryable_error`` / ``terminal_error``) onto the
   console vocabulary (``succeeded`` / ``failed``) and calls
   ``update_run``,
4. and, when the run was a **pipeline's source run**, fans its records out
   to that pipeline's sinks (Pipeline plane P2 — see
   :mod:`control_plane_api.pipeline_sinks`). A run completing is precisely
   the moment its records exist, which is why the push plane hangs off
   here rather than polling.

The runtime worker routes ``ok`` / ``retryable_error`` results to
``cf.results.{connector}`` but *terminal* failures (auth errors, policy
denials, unknown connectors, …) to the dead-letter topic
``cf.dlq.{connector}`` — wrapped in an envelope carrying both the
original ``RunRequest`` and the failed ``RunResult``. Without consuming
the DLQ too, a run that fails terminally (e.g. a bad upstream token)
would sit at ``pending`` forever in the console. We subscribe to both
and unwrap the DLQ envelope so terminal failures land as ``failed``.

It is best-effort and self-healing: connection failures are retried with
a fixed backoff so a broker that is briefly unavailable at boot never
crashes the API. Disabled entirely when no broker or no connectors are
configured (the default for tests and the in-memory dev loop).

We deliberately parse the ``RunResult`` wire shape as a plain dict rather
than importing ``runtime_worker`` — that keeps the control plane free of
the worker's (heavier) dependency tree; the JSON contract is stable and
small.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from control_plane_api.pipeline_sinks import apply_fan_out

if TYPE_CHECKING:  # pragma: no cover - typing only
    from control_plane_api.records import RunRecord
    from control_plane_api.repository import Repository

log = logging.getLogger(__name__)

RESULTS_TOPIC_PREFIX = "cf.results."
DLQ_TOPIC_PREFIX = "cf.dlq."

#: Runtime ``RunResult.status`` -> console ``RunRecord.status``.
#: ``ok`` / ``retryable_error`` arrive on ``cf.results.*``; ``terminal_error``
#: arrives (wrapped) on ``cf.dlq.*``. All three are mapped here.
_STATUS_MAP = {
    "ok": "succeeded",
    "retryable_error": "failed",
    "terminal_error": "failed",
}


def _results_topic(connector: str) -> str:
    return f"{RESULTS_TOPIC_PREFIX}{connector}"


def _dlq_topic(connector: str) -> str:
    return f"{DLQ_TOPIC_PREFIX}{connector}"


class RunResultsConsumer:
    """Background consumer bridging run results into the runs table."""

    def __init__(
        self,
        *,
        repository: Repository,
        bootstrap_servers: str,
        group_id: str,
        connectors: list[str],
        retry_backoff_seconds: float = 3.0,
        lineage_collector: Any = None,
        sink_resolver: Any = None,
    ) -> None:
        self._repo = repository
        self._bootstrap = bootstrap_servers
        self._group_id = group_id
        # Consume both the happy-path results topics and the dead-letter
        # topics so terminal failures also transition the run out of
        # ``pending`` (otherwise a bad token / policy deny hangs forever).
        self._topics = [_results_topic(c) for c in connectors] + [
            _dlq_topic(c) for c in connectors
        ]
        self._backoff = retry_backoff_seconds
        self._task: asyncio.Task[None] | None = None
        self._consumer: Any = None
        self._stopped = asyncio.Event()
        # Shared in-process lineage collector (optional). When present we
        # emit a COMPLETE/ABORT lineage event on run finish, keyed by the
        # *console* run id, closing the START event the ``:execute`` path
        # emitted at dispatch.
        self._lineage = lineage_collector
        # Pipeline-plane sink resolver (P2). A completed run that carries a
        # ``pipeline_run_id`` is a pipeline's *source* run, so its records
        # are fanned out to that pipeline's sinks here — the run finishing
        # is exactly the moment the records exist. ``None`` disables
        # fan-out (offline tests, and any deployment with no sinks wired).
        self._sinks = sink_resolver

    @property
    def enabled(self) -> bool:
        return bool(self._bootstrap and self._topics)

    async def start(self) -> None:
        """Launch the consume loop as a background task (non-blocking)."""

        if not self.enabled:
            log.info(
                "run-results consumer disabled (bootstrap=%r topics=%r)",
                self._bootstrap,
                self._topics,
            )
            return
        self._stopped.clear()
        self._task = asyncio.create_task(self._run(), name="run-results-consumer")
        log.info("run-results consumer started for topics=%s", self._topics)

    async def stop(self) -> None:
        self._stopped.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:  # pragma: no cover - shutdown
                pass
            self._task = None

    async def _run(self) -> None:
        # Imported lazily so the [kafka] dependency is only needed when
        # the consumer is actually enabled.
        from aiokafka import AIOKafkaConsumer

        while not self._stopped.is_set():
            consumer = AIOKafkaConsumer(
                *self._topics,
                bootstrap_servers=self._bootstrap,
                group_id=self._group_id,
                enable_auto_commit=True,
                auto_offset_reset="earliest",
                value_deserializer=lambda b: b,
                # A large ``RunResult`` (e.g. a page of rich GitHub PRs) can
                # exceed aiokafka's 1 MiB default fetch size; align with the
                # runtime worker's 10 MiB ceiling so results are never stranded.
                max_partition_fetch_bytes=10 * 1024 * 1024,
                fetch_max_bytes=10 * 1024 * 1024,
            )
            try:
                await consumer.start()
                self._consumer = consumer
                async for msg in consumer:
                    if self._stopped.is_set():
                        break
                    try:
                        await self._handle(msg.value)
                    except Exception:  # pragma: no cover - never kill the loop
                        log.exception("run-results consumer: failed to handle message")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "run-results consumer: connection error (%s); retrying in %.1fs",
                    exc,
                    self._backoff,
                )
                await asyncio.sleep(self._backoff)
            finally:
                self._consumer = None
                try:
                    await consumer.stop()
                except Exception:  # pragma: no cover - best-effort close
                    pass

    async def _handle(self, raw: bytes) -> None:
        payload = json.loads(raw)
        await self.apply_result(payload)

    async def apply_result(self, payload: dict[str, Any]) -> RunRecord | None:
        """Correlate one RunResult payload and update the run record.

        Split out from the Kafka plumbing so it is unit-testable without a
        broker. Returns the updated record, or ``None`` when the result
        could not be correlated (unknown/missing ``run_id``).

        Accepts both wire shapes: a bare ``RunResult`` (``cf.results.*``)
        and a DLQ envelope ``{"request": ..., "result": RunResult}``
        (``cf.dlq.*``). The envelope is unwrapped to the inner result.
        """

        # DLQ envelope → unwrap to the failed RunResult it carries.
        if "result" in payload and isinstance(payload["result"], dict):
            payload = payload["result"]

        external_id = payload.get("run_id")
        if not external_id:
            return None

        record = await self._repo.get_run_by_external_id(external_id)
        if record is None:
            # The dispatch may not have persisted external_run_id yet, or
            # this result belongs to a run dispatched outside the console.
            log.debug(
                "run-results consumer: no run for external_run_id=%s", external_id
            )
            return None

        runtime_status = str(payload.get("status", ""))
        mapped = _STATUS_MAP.get(runtime_status, "failed")

        updated = record.model_copy(
            update={
                "status": mapped,
                "records": list(payload.get("records") or []),
                "error_type": payload.get("error_type"),
                "error_message": payload.get("error_message"),
                "attempts": int(payload.get("attempts", record.attempts)),
                "finished_at": datetime.now(UTC),
            }
        )
        saved = await self._repo.update_run(updated)
        await self._record_completion_lineage(saved)
        await self.fan_out_pipeline_sinks(saved)
        return saved

    async def fan_out_pipeline_sinks(self, record: RunRecord) -> None:
        """Deliver a completed pipeline source run's records to its sinks (P2).

        Thin delegate to :func:`~control_plane_api.pipeline_sinks.apply_fan_out`,
        which is shared with the other lane a run can finish through
        (``PATCH /v1/runs/{id}``) so a pipeline cannot be left with
        ``pending`` deliveries depending on how its source completed.
        """

        await apply_fan_out(self._repo, self._sinks, record)

    async def _record_completion_lineage(self, record: RunRecord) -> None:
        """Best-effort: emit a COMPLETE/ABORT lineage event on run finish.

        Keyed by the *console* run id (``record.id``) so it joins the
        START event the ``:execute`` path emitted at dispatch. Looks up the
        instance to name the dataset ``{package}:{connection}``. Never
        raises — lineage is telemetry, not a correctness dependency.
        """

        if self._lineage is None:
            return
        try:
            inst = await self._repo.get_connector_instance(record.instance_id)
            if inst is None:
                return
            from control_plane_api.routers.lineage import (
                DatasetRef,
                LineageEventRecord,
            )

            dataset = DatasetRef(namespace=inst.package_name, name=inst.name)
            job = DatasetRef(
                namespace="cf", name=f"{inst.package_name}.{record.capability}"
            )
            await self._lineage.record(
                LineageEventRecord(
                    event_type="COMPLETE" if record.status == "succeeded" else "ABORT",
                    job=job,
                    run_id=record.id,
                    outputs=(dataset,),
                    producer="control-plane-api",
                )
            )
        except Exception:  # pragma: no cover - best-effort telemetry
            log.debug("lineage COMPLETE emit skipped for run %s", record.id, exc_info=True)


__all__ = ["RunResultsConsumer"]

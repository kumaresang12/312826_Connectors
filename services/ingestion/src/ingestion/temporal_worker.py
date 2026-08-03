"""Temporal adapter for durable ingestion (A-P1).

Wraps the wire-free :func:`ingestion.durable.run_ingestion` in a Temporal
**workflow + activity** so a terabyte-scale backfill survives worker death:
Temporal persists workflow state, retries the activity, and the activity
resumes from the **last heartbeated page cursor** rather than restarting the
corpus.

Import posture
--------------
``temporalio`` is an **optional** dependency (the ``temporal`` extra). This
module imports it at module top-level, so importing *this module* requires the
extra — callers that don't operate Temporal simply never import it and keep
using :class:`ingestion.Ingestor`. The rest of the ``ingestion`` package stays
import-clean without ``temporalio`` (nothing here is re-exported from
``ingestion.__init__``).

Design
------
- The **workflow** is deterministic and tiny: it just executes one activity
  with a retry policy + heartbeat timeout and returns its result. Durable
  progress lives in the activity's heartbeat details (the page cursor).
- The **activity** resolves the worker-held :class:`IngestionRegistry`, reads
  any prior heartbeat cursor (set on a previous, crashed attempt), and calls
  ``run_ingestion`` with ``activity.heartbeat`` as the per-page callback.
- The registry is bound to the worker process (not serialized) by making the
  activity a **method** of :class:`IngestionActivities`.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from typing import TYPE_CHECKING

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

if TYPE_CHECKING:
    # Type-only import: the reporter drags in ``httpx``. Keeping it out of the
    # runtime import graph means this module (which hosts a workflow definition
    # re-imported by Temporal's sandbox) stays wire-free.
    from ingestion.run_reporter import RunReporter

with workflow.unsafe.imports_passed_through():
    # These are deterministic, dependency-light pydantic models + the pure
    # driver; safe to import inside the workflow sandbox pass-through so the
    # workflow can reference the request/result types.
    from ingestion.durable import (
        IngestionRegistry,
        IngestRequest,
        IngestResult,
        IngestTuning,
        resolve_auto,
        run_ingestion,
    )

#: Default Temporal task queue for ingestion workers.
INGEST_TASK_QUEUE = "cf-ingestion"

#: Default activity heartbeat timeout. A dead worker is detected (and the
#: activity retried, resuming from the last heartbeated page cursor) only after
#: this elapses, so it trades crash-detection latency against false positives on
#: a slow page. Overridable per run via ``IngestRequest.heartbeat_timeout_seconds``.
DEFAULT_HEARTBEAT_TIMEOUT_SECONDS = 120

#: Interval of the background liveness pulse. Well under the heartbeat timeout so
#: a single slow page — e.g. extracting a large PDF into thousands of chunks —
#: keeps heartbeating even though page-boundary heartbeats are minutes apart. The
#: per-page prepare runs in worker threads (see ``workflow._prepare_page``), so
#: the event loop stays free to fire this pulse.
PULSE_INTERVAL_SECONDS = 25

#: Registered activity name (referenced by the workflow as a string so the
#: workflow never imports the bound activity instance).
INGEST_ACTIVITY = "cf_ingest_corpus"


class IngestionActivities:
    """Activity implementations bound to a worker-held registry.

    An optional :class:`~ingestion.run_reporter.RunReporter` surfaces each run
    on the control-plane's ``/v1/runs`` store (so it shows in the CF console
    alongside connector runs). Reporting is best-effort: it never affects the
    activity's success or the workflow's durability.
    """

    def __init__(
        self,
        registry: IngestionRegistry,
        *,
        reporter: RunReporter | None = None,
        tuning: IngestTuning | None = None,
    ) -> None:
        self._registry = registry
        self._reporter = reporter
        #: A-P4 throughput knobs applied to every run this worker executes.
        self._tuning = tuning

    def _connection_for(self, request: IngestRequest) -> str | None:
        """Resolve the bound connection id for this run's tenant, if known.

        Looked up from the worker-held registry (the provider holds a binding
        per tenant). Best-effort: any miss leaves the reporter to fall back to
        the connector name, so a display detail never breaks an ingest.
        """
        try:
            entry = self._registry.resolve(request.connector, request.corpus)
        except KeyError:
            return None
        conn_for = getattr(entry.provider, "connection_for", None)
        if not callable(conn_for):
            return None
        try:
            result = conn_for(request.tenant)
        except Exception:  # pragma: no cover - defensive; provider is ours
            return None
        return result if isinstance(result, str) and result else None

    async def _resolve_mode(
        self, request: IngestRequest, *, connection: str | None
    ) -> IngestRequest:
        """Lower an ``auto`` request using the last run's cursor from the store.

        Only ``auto`` triggers a lookup; ``backfill`` / ``delta`` pass straight
        through. Without a reporter (no run store to read), ``auto`` becomes a
        fresh backfill — the same safe default as the pure driver.
        """
        if request.mode != "auto":
            return request
        cursor: str | None = None
        if self._reporter is not None:
            cursor = await self._reporter.latest_cursor(
                tenant=request.tenant,
                instance_id=connection or request.connector,
                corpus=request.corpus,
            )
        return resolve_auto(request, cursor)

    @activity.defn(name=INGEST_ACTIVITY)
    async def ingest_corpus(self, request: IngestRequest) -> IngestResult:
        # Resume from the last page cursor heartbeated by a prior (crashed)
        # attempt, if any — this is what makes a TB backfill resume mid-run
        # instead of restarting the corpus.
        resume_cursor: str | None = None
        info = activity.info()
        if info.heartbeat_details:
            candidate = info.heartbeat_details[-1]
            if isinstance(candidate, str):
                resume_cursor = candidate

        # Last durable cursor, updated at each page boundary and re-sent by the
        # background pulse so liveness never depends on page duration.
        last_cursor: str | None = resume_cursor

        def _heartbeat(cursor: str | None) -> None:
            # Heartbeat the cursor so Temporal both keeps the activity alive
            # and records a resume point at every page boundary.
            nonlocal last_cursor
            last_cursor = cursor
            activity.heartbeat(cursor)

        async def _pulse() -> None:
            # Keep the activity alive during a long page (e.g. a huge PDF being
            # extracted + chunked). Re-sends the last known cursor so a crash
            # still resumes from the last completed page, never mid-page.
            while True:
                await asyncio.sleep(PULSE_INTERVAL_SECONDS)
                with contextlib.suppress(Exception):
                    activity.heartbeat(last_cursor)

        # The connection id (resolved from the registry for this tenant) is
        # reported as the run's instance_id so it links to its connection card,
        # and is the key the cursor lookup uses to find the last run.
        connection = self._connection_for(request)

        # Lower an ``auto`` request to a concrete backfill/delta: resume from the
        # last succeeded run's cursor if there is one, else full backfill. Done
        # here (not in the pure driver) because it needs the run store. A resume
        # after a mid-run crash still wins via the heartbeat cursor below.
        request = await self._resolve_mode(request, connection=connection)

        # Mark the run 'running' for this attempt. On a resume (attempt > 1) this
        # upserts the SAME row, so the console shows one run spanning the crash.
        if self._reporter is not None:
            await self._reporter.start(
                request,
                workflow_id=info.workflow_id,
                attempt=info.attempt,
                connection=connection,
            )

        pulse = asyncio.create_task(_pulse())
        try:
            # Typed local: the `imports_passed_through` block makes mypy treat
            # `run_ingestion` loosely, so pin the result type explicitly.
            result: IngestResult = await run_ingestion(
                self._registry,
                request,
                resume_cursor=resume_cursor,
                on_page=_heartbeat,
                tuning=self._tuning,
            )
        except Exception as exc:
            # Report the failed attempt, then re-raise so Temporal's retry
            # policy still governs the workflow. A subsequent attempt upserts
            # 'running' again, so the terminal console state converges with the
            # workflow's.
            if self._reporter is not None:
                await self._reporter.finish(
                    request,
                    workflow_id=info.workflow_id,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise
        else:
            if self._reporter is not None:
                await self._reporter.finish(
                    request,
                    workflow_id=info.workflow_id,
                    status="succeeded",
                    result=result,
                )
            return result
        finally:
            # Stop the liveness pulse whatever the outcome.
            pulse.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pulse


@workflow.defn(name="CfIngestCorpusWorkflow")
class IngestCorpusWorkflow:
    """Durable orchestration for one corpus backfill/delta."""

    @workflow.run
    async def run(self, request: IngestRequest) -> IngestResult:
        # `result_type` gives Temporal the concrete return model for the
        # string-named activity; the typed local pins it for mypy (the string
        # form is otherwise inferred as Any).
        heartbeat_timeout_seconds = (
            request.heartbeat_timeout_seconds or DEFAULT_HEARTBEAT_TIMEOUT_SECONDS
        )
        result: IngestResult = await workflow.execute_activity(
            INGEST_ACTIVITY,
            request,
            result_type=IngestResult,
            # A backfill can run for hours; give the activity a long ceiling
            # but a short heartbeat timeout so a dead worker is detected fast
            # and the activity retried (resuming from the last page cursor).
            start_to_close_timeout=timedelta(hours=12),
            heartbeat_timeout=timedelta(seconds=heartbeat_timeout_seconds),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(minutes=1),
                # 0 == unlimited: a transient upstream/worker failure must not
                # abandon a long ingest. TerminalErrors should be modelled as
                # non-retryable by the source when needed.
                maximum_attempts=0,
            ),
        )
        return result


def build_worker(
    client: Client,
    registry: IngestionRegistry,
    *,
    task_queue: str = INGEST_TASK_QUEUE,
    reporter: RunReporter | None = None,
    tuning: IngestTuning | None = None,
) -> Worker:
    """Return a Temporal ``Worker`` serving the ingest workflow + activity.

    ``reporter`` (optional) surfaces runs on the control-plane's ``/v1/runs``
    store; omit it and runs stay Temporal-only (the prior behaviour).
    ``tuning`` (optional, A-P4) bounds per-page concurrency + upsert batch size.
    """

    activities = IngestionActivities(registry, reporter=reporter, tuning=tuning)
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[IngestCorpusWorkflow],
        activities=[activities.ingest_corpus],
    )


async def connect(target_host: str, *, namespace: str = "default") -> Client:
    """Connect a Temporal client with the pydantic data converter.

    The pydantic converter lets :class:`IngestRequest` / :class:`IngestResult`
    cross the workflow/activity boundary without bespoke (de)serialisation.
    """

    return await Client.connect(
        target_host, namespace=namespace, data_converter=pydantic_data_converter
    )


async def start_ingestion(client: Client, request: IngestRequest) -> IngestResult:
    """Start (or attach to) the corpus workflow and await its result.

    The deterministic workflow id means a re-submit of the same corpus
    converges on the running workflow rather than spawning a duplicate.
    """

    handle = await client.start_workflow(
        IngestCorpusWorkflow.run,
        request,
        id=request.temporal_id(),
        task_queue=INGEST_TASK_QUEUE,
    )
    return await handle.result()


__all__ = [
    "INGEST_ACTIVITY",
    "INGEST_TASK_QUEUE",
    "IngestCorpusWorkflow",
    "IngestionActivities",
    "build_worker",
    "connect",
    "start_ingestion",
]

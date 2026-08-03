"""Webhook receiver that lands connector records in Enterprise Memory.

This is the missing half of ``docs/connectors/sink_webhook.md`` **option 1**. The
northbound webhook plane can deliver a tenant's connector output to any
HTTPS endpoint, but it delivers a *fixed* ``EventEnvelope`` JSON body with
HMAC headers and nothing else — no destination auth, no body templating, no
transform hook. An external memory service (Cognee) speaks neither that
schema nor that auth, so a webhook subscription cannot point at it directly.
This module is the translator that makes the subscription useful:

    connector run ──▶ cf.results.* ──▶ northbound-events ──▶ cf.events.*
                                                                  │
                          northbound-webhooks (signs, retries, DLQ)
                                                                  │
                                                                  ▼
                        POST /hooks/cf  ──▶ [this] ──▶ Enterprise Memory

Why it reuses the lane instead of forwarding records
----------------------------------------------------
The naive shim POSTs ``payload.records`` straight at Cognee, which throws
away every governance guarantee the platform resolved: chunking, DLP
refusal, sensitivity classification, citations, ACL scope, and the
replace-on-``doc_id`` semantics that keep edited documents from
accumulating stale chunks (``docs/connectors/sink_webhook.md`` §3.2 and §5).

None of that has to be given up. The envelope carries the same raw records
the connector emitted, so wrapping them in a one-page
:class:`~ingestion.source.Source` and handing that to
:func:`~ingestion.workflow.backfill_workflow` runs the *identical* pipeline
the Temporal lane runs — same mapping (:func:`record_from_raw`), same
chunker, same DLP profile, same classifier, same upsert. What differs is
only the trigger and the transport: events instead of a schedule, HTTP
instead of an in-process call. Delta cursors and run reporting stay with the
lane, because a webhook delivery has no durable run of its own.

Why the envelope does not carry the bytes
-----------------------------------------
An event is a Kafka message, and Kafka is deliberately bounded: the
``:execute`` path refuses a buffered result over 4 MiB so a run cannot exceed
the broker's ceiling. If bodies rode along in the envelope, object size would
decide whether a document could be ingested — per *batch*, so one large object
would block its neighbours too.

So bodies do not ride along. The envelope carries provenance and document ids,
and this receiver fetches each body straight from the source through the
connector's own :attr:`~cf_core.ingestion.IngestionSpec.fetch_capability`
(:mod:`ingestion.hydrate`), one document at a time. A body that *did* arrive
inline is used as-is, and a body the producing run truncated is re-fetched
whole, so either shape of delivery works and size stops mattering.

Delivery semantics
------------------
The sender retries non-2xx with backoff and dead-letters on exhaustion, so
the status code chosen here decides whether a delivery is retried:

* ``401`` — bad/absent signature. Retried, then dead-lettered: the right
  outcome for a secret mismatch, which is a configuration error a human
  must fix, and which should stay visible in the DLQ until they do.
* ``200 {"status": "ignored"}`` — well-formed but nothing to ingest (a
  failed run, an empty record set, a capability with no ingestion corpus).
  Deliberately *not* an error: retrying would never change the outcome.
* ``200 {"status": "duplicate"}`` — this event id is already done or in
  flight.
* ``200 {"status": "ingested"}`` — finished within the sender's patience,
  reported with full counts.
* ``202 {"status": "accepted"}`` — still running; the receiver owns it now.
* ``503`` — ingest failed *within* that patience. Retried, which is what we
  want: a brief Cognee outage should not lose a delivery.

Why a delivery may outlive its own HTTP request
-----------------------------------------------
The sender allows **10 seconds** per attempt (``request_timeout_seconds``,
kept small on purpose so one hung subscriber cannot starve its delivery
concurrency) and retries six times before dead-lettering. Fetching and
extracting a large object takes minutes — the reference bucket's 29.5 MiB
PDF takes about four — so a receiver that only answered when the work was
finished could never satisfy that budget. Worse, it would look like a
*sender* problem while being an own goal: every attempt times out client-side
while the server keeps working, so six attempts start six ingests of the same
object, and the delivery is dead-lettered even though the documents landed.
That is exactly what happened before this was fixed — one event ingested
three times over ten minutes, then DLQ'd.

So the work is started as a task and awaited only for
``CF_INGEST_SINK_SYNC_BUDGET_S`` (8s, inside the sender's 10). Deliveries
that fit — ordinary ones — behave exactly as before: full counts in the
response, and a failure returning 503 for the sender to retry, which is the
stronger contract because the sender's retry is durable. A delivery that
does not fit is acknowledged with 202 and finishes in the background, and
the event id is claimed at that moment so the retries already queued behind
it return ``duplicate`` instead of duplicating the work.

The trade is deliberate: past the handoff the sender is out of the loop, so
retrying is the receiver's job (``CF_INGEST_SINK_ATTEMPTS``, in-process only)
and outcomes go to ``/statusz`` rather than to an HTTP status code. A crash
mid-ingest loses that delivery, which is the price of accepting work that
cannot fit in a request. Re-trigger the run to recover.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from cf_core.events import EventEnvelope
from cf_core.ingestion import IngestionSpec
from cf_core.residency import DataClass

# Imported at module scope, not lazily inside the factory: this module uses
# postponed annotations, so FastAPI resolves the handler's ``Request``
# annotation against module globals. A function-local import leaves it
# unresolvable and FastAPI silently degrades it to a *query parameter*, which
# turns every delivery into a 422. FastAPI is a hard dependency of this
# service anyway (it already ships the trigger API).
from cf_sdk import TerminalError
from fastapi import FastAPI, HTTPException, Request, Response, status
from pydantic import ValidationError

from ingestion.connector_source import record_from_raw
from ingestion.hydrate import BodyHydrator, BodyTooLarge, BodyUnavailable, needs_body
from ingestion.memory import EnterpriseMemoryPort
from ingestion.memory_backend import build_memory, describe_backend
from ingestion.record import IngestedRecord
from ingestion.source import Page
from ingestion.workflow import backfill_workflow

log = logging.getLogger(__name__)

#: Header names the webhook plane signs with. Lower-cased because Starlette
#: normalises inbound header keys.
SIGNATURE_HEADER = "x-cf-signature"
TIMESTAMP_HEADER = "x-cf-timestamp"
EVENT_ID_HEADER = "x-cf-event-id"
DELIVERY_ID_HEADER = "x-cf-delivery-id"

SIGNATURE_VERSION = "v1"

DEFAULT_PATH = "/hooks/cf"
DEFAULT_PORT = 8093
DEFAULT_TOLERANCE_SECONDS = 300
DEFAULT_DEDUPE_CAPACITY = 10_000

#: Appended to the connector's declared corpus for documents that arrive this
#: way. Two reasons, and both are why this defaults to non-empty rather than
#: writing into the lane's corpus: it keeps the webhook path's documents
#: identifiable in the memory backend, and it stops the two writers from
#: racing. ``upsert_batch`` replaces a document by delete-then-add, which is
#: not atomic, so the lane and this receiver both writing the same
#: ``(tenant, corpus, doc_id)`` could interleave into a lost or duplicated
#: document. Set ``CF_INGEST_SINK_CORPUS_SUFFIX=""`` to converge them anyway.
DEFAULT_CORPUS_SUFFIX = "-webhook"

#: Body bytes a page accumulates before the workflow upserts it. Bounds how
#: much of a delivery is held in memory at once, and — because one upsert is
#: one ``cognify`` — how often graph building runs. 8 MiB keeps ordinary
#: documents batched into a single upsert while giving a genuinely large one a
#: page of its own. Tunable via ``CF_INGEST_SINK_PAGE_BYTES``.
DEFAULT_PAGE_BYTES = 8 * 1024 * 1024

#: How long a delivery is awaited before it is acknowledged with 202 and left
#: to finish in the background. Under the sender's 10 s per-attempt timeout, so
#: a delivery that *can* be reported synchronously is, leaving the sender's
#: durable retry in charge of it.
DEFAULT_SYNC_BUDGET_SECONDS = 8.0

#: Attempts for a delivery that has already been acknowledged. Only reachable
#: after handoff: inside the synchronous window a failure is reported as 503
#: and the *sender* retries, which is more durable than anything in process.
DEFAULT_BACKGROUND_ATTEMPTS = 3
DEFAULT_RETRY_BASE_SECONDS = 5.0

#: Outcomes kept for ``/statusz``. The sender cannot learn the result of a
#: delivery it stopped waiting for, so the receiver has to say somewhere.
DEFAULT_HISTORY = 50

#: How long shutdown waits for accepted work to finish. Bounded: a container
#: stop should not hang on a multi-minute ingest, but dropping one silently
#: with no log line is worse.
DEFAULT_DRAIN_SECONDS = 60.0


class SignatureError(Exception):
    """Raised when a delivery's HMAC cannot be verified."""


def verify_signature(
    *,
    secret: bytes,
    body: bytes,
    timestamp_header: str,
    signature_header: str,
    now: int,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> None:
    """Verify one delivery's signature. Raises :class:`SignatureError`.

    Deliberately a local copy of ``northbound_webhooks.signing`` rather than
    an import: that module documents itself as the reference implementation
    for *subscribers to vendor*, and a receiver reaching into the sender's
    package would couple two services that are otherwise independent. The
    scheme is ``HMAC-SHA256(secret, f"{timestamp}." + body)``, hex, prefixed
    ``v1=``; the timestamp is inside the MAC so a captured body cannot be
    replayed once the skew window closes.
    """
    if not signature_header.startswith(f"{SIGNATURE_VERSION}="):
        raise SignatureError(f"unknown signature scheme: {signature_header!r}")
    try:
        ts = int(timestamp_header)
    except ValueError as exc:
        raise SignatureError("timestamp is not an integer") from exc
    if ts <= 0:
        raise SignatureError("timestamp must be positive")
    if abs(now - ts) > tolerance_seconds:
        raise SignatureError(f"timestamp {ts} outside tolerance ({tolerance_seconds}s) of {now}")
    provided = signature_header[len(SIGNATURE_VERSION) + 1 :]
    expected = hmac.new(secret, f"{ts}.".encode() + body, sha256).hexdigest()
    if not hmac.compare_digest(provided, expected):
        raise SignatureError("signature mismatch")


class SeenStore:
    """Bounded LRU of event ids that are done, or in flight and claimed.

    A key is remembered when the delivery either finishes or is handed off to
    the background, and :meth:`forget` puts it back if that background work
    ultimately fails. So an id is unseen exactly when reprocessing it would
    help — which makes a retry either honoured or answered ``duplicate``, never
    both and never a second concurrent ingest of the same object.

    Process-local: a restart re-accepts a redelivery, which the upsert path
    tolerates because replacing a document by ``doc_id`` is idempotent.
    """

    __slots__ = ("_capacity", "_keys")

    def __init__(self, *, capacity: int = DEFAULT_DEDUPE_CAPACITY) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._keys: OrderedDict[str, None] = OrderedDict()

    def seen(self, key: str) -> bool:
        if key in self._keys:
            self._keys.move_to_end(key)
            return True
        return False

    def remember(self, key: str) -> None:
        if key in self._keys:
            self._keys.move_to_end(key)
            return
        self._keys[key] = None
        while len(self._keys) > self._capacity:
            self._keys.popitem(last=False)

    def forget(self, key: str) -> None:
        self._keys.pop(key, None)


@dataclass(frozen=True, slots=True)
class SinkSettings:
    """Receiver configuration, env prefix ``CF_INGEST_SINK_``."""

    secret: bytes
    path: str = DEFAULT_PATH
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS
    dedupe_capacity: int = DEFAULT_DEDUPE_CAPACITY
    corpus_suffix: str = DEFAULT_CORPUS_SUFFIX
    #: Fetch bodies the delivery did not carry. On by default: without it a
    #: metadata-only event — the cheap, size-independent shape — ingests
    #: nothing. Set ``CF_INGEST_SINK_HYDRATE=0`` to ingest strictly what the
    #: envelope carried, which needs no control-plane or Vault access.
    hydrate: bool = True
    page_bytes: int = DEFAULT_PAGE_BYTES
    sync_budget_seconds: float = DEFAULT_SYNC_BUDGET_SECONDS
    background_attempts: int = DEFAULT_BACKGROUND_ATTEMPTS
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS
    history: int = DEFAULT_HISTORY
    drain_seconds: float = DEFAULT_DRAIN_SECONDS

    @classmethod
    def from_env(cls) -> SinkSettings:
        secret = os.environ.get("CF_INGEST_SINK_SECRET", "").strip()
        if not secret:
            # No unsigned mode, not even for local dev: an endpoint that
            # ingests whatever is POSTed at it is an injection path straight
            # into the tenant's memory, and the sender always signs.
            raise RuntimeError(
                "CF_INGEST_SINK_SECRET is required — it must match the "
                "`secret` of the webhook subscription pointing here"
            )
        suffix = os.environ.get("CF_INGEST_SINK_CORPUS_SUFFIX")
        return cls(
            secret=secret.encode(),
            path=os.environ.get("CF_INGEST_SINK_PATH", DEFAULT_PATH),
            tolerance_seconds=int(
                os.environ.get("CF_INGEST_SINK_TOLERANCE_S", DEFAULT_TOLERANCE_SECONDS)
            ),
            dedupe_capacity=int(
                os.environ.get("CF_INGEST_SINK_DEDUPE_CAPACITY", DEFAULT_DEDUPE_CAPACITY)
            ),
            corpus_suffix=(DEFAULT_CORPUS_SUFFIX if suffix is None else suffix),
            hydrate=os.environ.get("CF_INGEST_SINK_HYDRATE", "1").strip().lower()
            not in {"0", "false", "no"},
            page_bytes=int(os.environ.get("CF_INGEST_SINK_PAGE_BYTES", DEFAULT_PAGE_BYTES)),
            sync_budget_seconds=float(
                os.environ.get("CF_INGEST_SINK_SYNC_BUDGET_S", DEFAULT_SYNC_BUDGET_SECONDS)
            ),
            background_attempts=int(
                os.environ.get("CF_INGEST_SINK_ATTEMPTS", DEFAULT_BACKGROUND_ATTEMPTS)
            ),
            drain_seconds=float(os.environ.get("CF_INGEST_SINK_DRAIN_S", DEFAULT_DRAIN_SECONDS)),
        )


class _EnvelopeSource:
    """Adapts an envelope's records to the ``Source`` protocol, fetching bodies.

    Pages are cut by **accumulated body bytes**, not by record count, because
    the two things a page boundary controls pull in opposite directions. The
    workflow upserts once per page, and an upsert is what triggers Cognee's
    ``cognify`` — so a page per document would multiply graph-building work (and
    its LLM bill) by the number of documents in a delivery. But a single page
    for the whole delivery would hold every body in memory at once, which is
    what we just stopped doing.

    A byte budget satisfies both: small documents ride together in one page and
    cost one upsert, while a document large enough to matter gets a page to
    itself and is released before the next is fetched.

    ``since`` is ignored — the sender decides what to deliver, and delta
    filtering already happened in the run that produced these records.

    A document whose body cannot be fetched for a *permanent* reason (too
    large, deleted upstream, connector not installed) is dropped from the
    delivery and recorded in :attr:`skipped`, so one bad object cannot stop its
    neighbours. Transient failures deliberately propagate: the caller turns
    those into a 503 and the sender retries the whole delivery.
    """

    __slots__ = (
        "_budget",
        "_connection_id",
        "_hydrator",
        "_records",
        "_spec",
        "hydrated",
        "skipped",
    )

    def __init__(
        self,
        records: Sequence[IngestedRecord],
        *,
        spec: IngestionSpec,
        connection_id: str,
        hydrator: BodyHydrator | None = None,
        page_bytes: int = DEFAULT_PAGE_BYTES,
    ) -> None:
        self._records = tuple(records)
        self._spec = spec
        self._connection_id = connection_id
        self._hydrator = hydrator
        self._budget = max(1, page_bytes)
        self.hydrated = 0
        self.skipped: list[tuple[str, str]] = []

    @property
    def records(self) -> tuple[IngestedRecord, ...]:
        return self._records

    async def pages(self, *, since: str | None = None) -> AsyncIterator[Page]:
        # Reset per iteration, not per instance: a retried delivery walks the
        # same source again, and counts that accumulated across attempts would
        # report more bodies fetched than documents delivered.
        self.hydrated = 0
        self.skipped = []
        batch: list[IngestedRecord] = []
        batched_bytes = 0
        cursor: str | None = None

        for record in self._records:
            resolved = record
            if self._hydrator is not None and needs_body(record):
                try:
                    resolved = await self._hydrator.hydrate(
                        record, spec=self._spec, connection_id=self._connection_id
                    )
                except (BodyTooLarge, BodyUnavailable, TerminalError) as exc:
                    log.warning("skipping %s: %s", record.doc_id, exc)
                    self.skipped.append((record.doc_id, str(exc)))
                    continue
                self.hydrated += 1

            batch.append(resolved)
            batched_bytes += _body_size(resolved)
            if resolved.cursor_value is not None and (
                cursor is None or resolved.cursor_value > cursor
            ):
                cursor = resolved.cursor_value
            if batched_bytes >= self._budget:
                yield Page(records=tuple(batch), next_cursor=cursor)
                batch, batched_bytes, cursor = [], 0, None

        if batch:
            yield Page(records=tuple(batch), next_cursor=cursor)


def _body_size(record: IngestedRecord) -> int:
    if record.body_bytes is not None:
        return len(record.body_bytes)
    return len(record.body)


class SpecResolver:
    """Resolves ``(connector, capability)`` to its declared ingestion spec.

    Read off the installed connector wheel's own ``ConnectorPackage``, so the
    receiver is connector-agnostic: whatever the lane would use for this
    capability is what gets used here, with no per-connector branching and
    nothing to update when a new connector ships.
    """

    def __init__(self, plugins: dict[str, Any] | None = None) -> None:
        if plugins is None:
            from ingestion.bootstrap import discover_plugins  # noqa: PLC0415

            plugins = discover_plugins()
        self._plugins = plugins
        self._cache: dict[tuple[str, str], tuple[IngestionSpec, str] | None] = {}

    async def resolve(self, connector: str, capability: str) -> tuple[IngestionSpec, str] | None:
        """Return ``(spec, connector_version)``, or ``None`` if unsupported."""
        key = (connector, capability)
        if key in self._cache:
            return self._cache[key]
        result: tuple[IngestionSpec, str] | None = None
        plugin_cls = self._plugins.get(connector)
        if plugin_cls is not None:
            pkg = await plugin_cls().spec()
            for spec in pkg.ingestion or ():
                if spec.capability == capability:
                    # The envelope carries no connector version, so take the
                    # installed wheel's — the same code that produced the
                    # records is the code whose version we record.
                    result = (spec, pkg.version)
                    break
        self._cache[key] = result
        return result


def _cursor_of(raw: dict[str, Any], field: str) -> str | None:
    value = raw.get(field)
    return None if value is None else str(value)


def records_from_envelope(
    envelope: EventEnvelope,
    *,
    spec: IngestionSpec,
    connector_version: str,
) -> list[IngestedRecord]:
    """Map an envelope's ``payload.records`` through the lane's own mapping."""
    raw_records = envelope.payload.get("records") or []
    declared = _declared_classes(envelope, len(raw_records))
    out: list[IngestedRecord] = []
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, dict):
            continue
        out.append(
            record_from_raw(
                raw,
                spec=spec,
                tenant=envelope.tenant_id,
                connector=envelope.connector,
                connector_version=connector_version,
                cursor=_cursor_of(raw, spec.cursor_field),
                index=index,
                doc_id_field=spec.doc_id_field,
                declared_data_class=declared[index],
            )
        )
    return out


def _declared_classes(
    envelope: EventEnvelope, count: int
) -> list[DataClass | None]:
    """Read ``payload.data_classes``, index-aligned with the records.

    A pipeline's ``classify`` step sends its verdicts alongside the records
    (Pipeline plane P5) because the records may arrive already redacted, so
    this lane's own scan cannot re-derive them (see
    :func:`ingestion.workflow._prepare_record`).

    Defensive about length and content on purpose: this is a signed but
    *remote* payload, and a producer that sent a short list, a null, or a
    class this build does not know must degrade to "no declared class" —
    falling back to local classification — rather than fail the delivery. A
    lost signal costs a possibly-weaker label on one document; a raised
    exception costs the whole batch.
    """

    raw = envelope.payload.get("data_classes")
    out: list[DataClass | None] = [None] * count
    if not isinstance(raw, list):
        return out
    for index, value in enumerate(raw[:count]):
        if not isinstance(value, str):
            continue
        try:
            out[index] = DataClass(value)
        except ValueError:
            log.warning("ignoring unknown data_class %r in envelope payload", value)
    return out


def _prepare_source(
    envelope: EventEnvelope,
    *,
    found: tuple[IngestionSpec, str] | None,
    corpus_suffix: str,
    hydrator: BodyHydrator | None,
    page_bytes: int = DEFAULT_PAGE_BYTES,
) -> tuple[_EnvelopeSource, IngestionSpec] | str:
    """Build the source for a delivery, or return why there is nothing to do.

    Returning the reason as a string rather than raising keeps every
    "well-formed but not ingestable" outcome on one path: the caller turns it
    into the ``200 ignored`` the sender must not retry.
    """
    if not envelope.payload.get("records"):
        return "envelope carries no records"
    if found is None:
        return (
            f"{envelope.connector} declares no ingestion corpus for "
            f"capability {envelope.capability!r}"
        )
    spec, connector_version = found
    override = envelope.payload.get("corpus")
    if isinstance(override, str) and override.strip():
        # A pipeline named its own corpus (Pipeline plane P2,
        # ``docs/connectors/pipelines.md``), so honour it verbatim and skip
        # the suffix. The suffix exists to stop the *global* webhook lane
        # from racing the Temporal lane over one connector-declared corpus;
        # a corpus the pipeline chose explicitly is already distinct by
        # construction, and silently renaming it would mean the sink wrote
        # somewhere the pipeline did not ask for.
        spec = spec.model_copy(update={"corpus": override.strip()})
    elif corpus_suffix:
        spec = spec.model_copy(update={"corpus": f"{spec.corpus}{corpus_suffix}"})

    records = records_from_envelope(envelope, spec=spec, connector_version=connector_version)
    if not records:
        return "no record in the envelope was a JSON object"

    missing = sum(1 for record in records if needs_body(record))
    if missing:
        if hydrator is None:
            return (
                f"{missing} of {len(records)} records carry no body and body "
                "fetching is disabled (CF_INGEST_SINK_HYDRATE=0)"
            )
        if not hydrator.supports(spec, envelope.connector):
            return (
                f"{missing} of {len(records)} records carry no body and "
                f"{envelope.connector} declares no fetch_capability to read one"
            )

    source = _EnvelopeSource(
        records,
        spec=spec,
        connection_id=envelope.connection_id,
        hydrator=hydrator,
        page_bytes=page_bytes,
    )
    return source, spec


class _Deliveries:
    """Runs deliveries, and decides which ones outlive their HTTP request.

    Holds the three pieces of state that make that safe: the lock that keeps
    two deliveries from interleaving writes to the same document, the claimed
    event ids, and the outcomes of work the sender is no longer waiting for.
    """

    def __init__(
        self,
        *,
        settings: SinkSettings,
        memory: EnterpriseMemoryPort,
        seen: SeenStore,
    ) -> None:
        self._settings = settings
        self._memory = memory
        self._seen = seen
        # `upsert_batch` replaces a document with a non-atomic
        # delete-then-add, so two deliveries carrying the same doc_id could
        # interleave into a lost or duplicated document. Webhook traffic is
        # low-rate, so serialising is the right way to trade throughput.
        self._lock = asyncio.Lock()
        # Strong references: asyncio only weakly references running tasks, so
        # an accepted delivery could be collected mid-ingest without this.
        self._inflight: set[asyncio.Task[dict[str, Any]]] = set()
        self._history: deque[dict[str, Any]] = deque(maxlen=max(1, settings.history))

    @property
    def snapshot(self) -> dict[str, Any]:
        return {"inflight": len(self._inflight), "recent": list(self._history)}

    async def submit(
        self,
        *,
        event_id: str,
        envelope: EventEnvelope,
        source: _EnvelopeSource,
        spec: IngestionSpec,
    ) -> tuple[bool, dict[str, Any]]:
        """Run a delivery, waiting only as long as the sender will.

        Returns ``(finished, payload)``. ``finished`` false means the work was
        acknowledged and continues in the background. Raises whatever the
        pipeline raised if it failed *while the caller was still waiting*, so
        that failure can be reported as a 503 and retried by the sender.
        """
        handed_off = asyncio.Event()
        task = asyncio.create_task(self._run(event_id, envelope, source, spec, handed_off))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)

        done, _ = await asyncio.wait({task}, timeout=self._settings.sync_budget_seconds)
        if task in done:
            return True, task.result()

        # Claim the id *before* answering, so the retries the sender has
        # already scheduled behind this one are answered `duplicate` instead of
        # starting the same ingest over again.
        self._seen.remember(event_id)
        handed_off.set()
        log.info(
            "accepted event=%s tenant=%s: still running after %.0fs, finishing in background",
            event_id,
            envelope.tenant_id,
            self._settings.sync_budget_seconds,
        )
        return False, {
            "status": "accepted",
            "event_id": event_id,
            "tenant": envelope.tenant_id,
            "corpus": spec.corpus,
            "documents_expected": len(source.records),
        }

    async def drain(self) -> None:
        """Wait, bounded, for accepted work at shutdown."""
        if not self._inflight:
            return
        log.info("draining %d accepted deliveries", len(self._inflight))
        _, pending = await asyncio.wait(self._inflight, timeout=self._settings.drain_seconds)
        for task in pending:
            task.cancel()
        if pending:
            log.error(
                "abandoned %d in-flight deliveries after %.0fs; re-trigger the run to recover",
                len(pending),
                self._settings.drain_seconds,
            )

    async def _run(
        self,
        event_id: str,
        envelope: EventEnvelope,
        source: _EnvelopeSource,
        spec: IngestionSpec,
        handed_off: asyncio.Event,
    ) -> dict[str, Any]:
        """Run the pipeline, retrying only once nobody is waiting on the reply.

        While the request is open a failure must reach the sender, whose retry
        is durable and dead-letter backed; retrying here would burn the
        caller's budget and hide the error. Once the delivery is acknowledged
        that option is gone, and this is the only retry there is.
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                async with self._lock:
                    outcome = await backfill_workflow(source, spec=spec, memory=self._memory)
            except Exception as exc:
                if not handed_off.is_set():
                    raise
                if attempt >= self._settings.background_attempts:
                    log.exception("ingest failed for accepted event %s, giving up", event_id)
                    # Unclaim it: nothing else will retry now, so a redelivery
                    # or a re-triggered run should be allowed to try again.
                    self._seen.forget(event_id)
                    self._record(
                        {
                            "status": "failed",
                            "event_id": event_id,
                            "attempts": attempt,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    raise
                delay = self._settings.retry_base_seconds * (2 ** (attempt - 1))
                log.warning(
                    "ingest attempt %d/%d failed for accepted event %s (%s); retrying in %.0fs",
                    attempt,
                    self._settings.background_attempts,
                    event_id,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
                continue

            self._seen.remember(event_id)
            log.info(
                "ingested event=%s tenant=%s corpus=%s docs=%d fetched=%d "
                "unavailable=%d chunks=%d refused=%d",
                event_id,
                envelope.tenant_id,
                spec.corpus,
                outcome.documents_seen,
                source.hydrated,
                len(source.skipped),
                outcome.chunks_upserted,
                outcome.chunks_refused,
            )
            result = {
                "status": "ingested",
                "event_id": event_id,
                "tenant": envelope.tenant_id,
                "corpus": spec.corpus,
                "documents_seen": outcome.documents_seen,
                "documents_skipped": outcome.documents_skipped,
                "bodies_fetched": source.hydrated,
                "bodies_unavailable": [
                    {"doc_id": doc_id, "reason": reason} for doc_id, reason in source.skipped
                ],
                "chunks_upserted": outcome.chunks_upserted,
                "chunks_refused": outcome.chunks_refused,
            }
            self._record(result)
            return result

    def _record(self, outcome: dict[str, Any]) -> None:
        self._history.append({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **outcome})


def create_app(
    *,
    settings: SinkSettings | None = None,
    memory: EnterpriseMemoryPort | None = None,
    resolver: SpecResolver | None = None,
    hydrator: BodyHydrator | None = None,
) -> Any:
    """Build the receiver app.

    ``memory`` defaults to :func:`~ingestion.memory_backend.build_memory`, so
    the sink honours ``CF_INGEST_MEMORY_BACKEND` exactly like the lane does —
    pointing this at a different memory service tomorrow is the same one-env-var
    change, with no code here to touch.
    """
    resolved = settings or SinkSettings.from_env()
    store = memory or build_memory()
    specs = resolver or SpecResolver()
    bodies = hydrator
    if bodies is None and resolved.hydrate:
        # Imported here so the non-hydrating configuration never touches Vault
        # wiring, and so a misconfigured Vault (address set, token missing)
        # fails loudly at startup rather than on the first delivery.
        from ingestion.vault_secrets import resolver_from_env  # noqa: PLC0415

        bodies = BodyHydrator(secrets=resolver_from_env())
    seen = SeenStore(capacity=resolved.dedupe_capacity)
    deliveries = _Deliveries(settings=resolved, memory=store, seen=seen)

    @asynccontextmanager
    async def lifespan(_: Any) -> AsyncIterator[None]:
        yield
        await deliveries.drain()

    app = FastAPI(title="ingestion-webhook-sink", version="0.1.0", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "ingestion-webhook-sink"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        return {
            "status": "ok",
            "memory": describe_backend(),
            "path": resolved.path,
            "hydrate": bodies is not None,
            "body_max_bytes": bodies.max_bytes if bodies is not None else 0,
        }

    @app.get("/statusz")
    async def statusz() -> dict[str, Any]:
        """Outcomes of deliveries the sender stopped waiting for.

        A 202 tells the sender "mine now", which means the HTTP status code can
        no longer carry the result. This is where it goes instead.
        """
        return deliveries.snapshot

    @app.post(resolved.path)
    async def receive(request: Request, response: Response) -> dict[str, Any]:
        # The signature covers the exact bytes on the wire, so verify before
        # any parsing — never re-serialise and sign a normalised variant.
        body = await request.body()
        headers = request.headers
        try:
            verify_signature(
                secret=resolved.secret,
                body=body,
                timestamp_header=headers.get(TIMESTAMP_HEADER, ""),
                signature_header=headers.get(SIGNATURE_HEADER, ""),
                now=int(time.time()),
                tolerance_seconds=resolved.tolerance_seconds,
            )
        except SignatureError as exc:
            log.warning("rejected delivery: %s", exc)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=f"signature: {exc}") from exc

        try:
            envelope = EventEnvelope.model_validate_json(body)
        except ValidationError as exc:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail=f"not an EventEnvelope: {exc}"
            ) from exc

        event_id = headers.get(EVENT_ID_HEADER) or envelope.id
        if seen.seen(event_id):
            return {"status": "duplicate", "event_id": event_id}

        payload_status = envelope.payload.get("status")
        if payload_status is not None and payload_status != "ok":
            # A failed or retrying run carries no usable records; the platform
            # already reported the failure on the run itself.
            return _ignored(event_id, f"run status is {payload_status!r}")
        found = await specs.resolve(envelope.connector, envelope.capability)
        prepared = _prepare_source(
            envelope,
            found=found,
            corpus_suffix=resolved.corpus_suffix,
            hydrator=bodies,
            page_bytes=resolved.page_bytes,
        )
        if isinstance(prepared, str):
            return _ignored(event_id, prepared)
        source, spec = prepared

        try:
            finished, payload = await deliveries.submit(
                event_id=event_id, envelope=envelope, source=source, spec=spec
            )
        except Exception as exc:  # memory backend down, parser blew up, ...
            log.exception("ingest failed for event %s", event_id)
            # 503 so the sender retries; a transient Cognee outage must not
            # silently drop a delivery.
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"ingest failed: {exc}"
            ) from exc
        if not finished:
            response.status_code = status.HTTP_202_ACCEPTED
        return payload

    return app


def _ignored(event_id: str, reason: str) -> dict[str, Any]:
    log.info("ignoring event %s: %s", event_id, reason)
    return {"status": "ignored", "event_id": event_id, "reason": reason}


def main(argv: Sequence[str] | None = None) -> int:
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="ingestion.webhook_sink")
    parser.add_argument("--host", default=os.environ.get("CF_INGEST_SINK_HOST", "0.0.0.0"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("CF_INGEST_SINK_PORT", DEFAULT_PORT))
    )
    parser.add_argument("--log-level", default=os.environ.get("CF_LOG_LEVEL", "info"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=args.log_level.upper())
    settings = SinkSettings.from_env()
    app = create_app(settings=settings)
    if args.check:
        assert app is not None
        return 0

    import uvicorn  # noqa: PLC0415

    print(f"ingestion-webhook-sink: {args.host}:{args.port}{settings.path} -> {describe_backend()}")
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DEFAULT_CORPUS_SUFFIX",
    "DEFAULT_PATH",
    "DEFAULT_PORT",
    "SeenStore",
    "SignatureError",
    "SinkSettings",
    "SpecResolver",
    "create_app",
    "main",
    "records_from_envelope",
    "verify_signature",
]

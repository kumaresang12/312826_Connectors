"""Backfill / delta workflow.

The two workflows are plain async functions so tests drive them
in-process. A Temporal adapter will register them as workflow +
activities later without changing this file's shape.

Workflow id
-----------
``ingest.{tenant}.{connector}.{corpus}`` -- deterministic per roadmap.
The id is used by the Temporal adapter as the workflow-run identifier
so restarts idempotently resume from the last checkpointed cursor.

Stages per record
-----------------
1. Parse ``body`` per ``body_mime`` via :mod:`cf_parse`.
2. Chunk with the manifest-declared token budget.
3. Classify sensitivity (source labels first, DLP regex fallback).
4. DLP scan the rendered chunk text; a REFUSE verdict drops the chunk
   and records the reason -- we never upsert refused content.
5. Upsert surviving chunks into :class:`EnterpriseMemoryPort`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from cf_core.ingestion import IngestionSpec
from cf_core.residency import DataClass
from cf_dlp import Action, RegexScanner, Scanner, scan_payload
from cf_dlp.profiles import PROFILE_STRICT, DlpProfile
from cf_parse import (
    ChunkerConfig,
    SensitivityConfig,
    SensitivityVerdict,
    chunk_blocks,
    classify,
    parse_html,
    parse_markdown,
    parse_text,
)

from ingestion.extract import ExtractionError, extract_text
from ingestion.memory import DocumentUpsert, EnterpriseMemoryPort
from ingestion.mime import is_parseable, requires_bytes
from ingestion.record import Citation, IngestedChunk, IngestedRecord
from ingestion.source import Source

log = logging.getLogger("ingestion.workflow")

#: A-P4 throughput defaults. A page's records are prepared (parse → chunk →
#: classify → DLP) with up to ``max_concurrency`` in flight, then the surviving
#: chunks are flushed to Enterprise Memory in ``upsert_batch_size`` groups, again
#: bounded by ``max_concurrency``. Both default to values that materially help a
#: real (network-bound) backend while staying safe for the in-memory fake. The
#: *observable outcome is invariant to these knobs* — merge is deterministic in
#: page order — so raising them never changes counters, cursor, or refusal order.
DEFAULT_MAX_CONCURRENCY = 8
DEFAULT_UPSERT_BATCH_SIZE = 32


@dataclass(frozen=True, slots=True)
class IngestTuning:
    """Throughput knobs for one run (A-P4).

    ``max_concurrency=1`` + ``upsert_batch_size=1`` reproduces the original
    strictly-sequential, one-upsert-per-document behaviour exactly.
    """

    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    upsert_batch_size: int = DEFAULT_UPSERT_BATCH_SIZE

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if self.upsert_batch_size < 1:
            raise ValueError("upsert_batch_size must be >= 1")


def workflow_id(*, tenant: str, connector: str, corpus: str) -> str:
    """Return the deterministic workflow id for a corpus."""

    return f"ingest.{tenant}.{connector}.{corpus}"


#: Per-run cap on how many :class:`DocumentReport`s the outcome retains. A TB
#: backfill can touch millions of documents — every one is *logged*, but only
#: the first ``MAX_DOCUMENT_REPORTS`` are kept in the (serialised) result so the
#: run envelope stays bounded. ``documents_reported`` records the true total.
MAX_DOCUMENT_REPORTS = 1000

#: Per-document outcome status.
DOC_CHUNKED = "chunked"
DOC_SKIPPED = "skipped"
DOC_EMPTY = "empty"
DOC_REFUSED = "refused"


@dataclass(slots=True)
class DocumentReport:
    """Per-document observability record — what each source file became.

    Answers "which file, how big, what type, how many chunks, and why" for a
    run, so a completed ingest is inspectable per-object rather than just as
    aggregate counters.
    """

    doc_id: str
    body_mime: str
    size_bytes: int
    chunks: int
    status: str
    refused: int = 0
    reason: str | None = None


@dataclass
class WorkflowOutcome:
    """Summary the runner returns to callers (and, later, Temporal).

    Populated by both :func:`backfill_workflow` and
    :func:`delta_workflow`. Fields are additive across pages so tests
    can assert totals over the whole run.
    """

    documents_seen: int = 0
    #: Records recognised but not parsed — a binary/unsupported ``body_mime``
    #: (e.g. an S3 image) or a decode/extract failure. Flagged, never chunked,
    #: never an error.
    documents_skipped: int = 0
    chunks_upserted: int = 0
    chunks_refused: int = 0
    last_cursor: str | None = None
    refused_reasons: list[str] = field(default_factory=list)
    # DataClass histogram -- what did we actually classify things as?
    data_class_counts: dict[DataClass, int] = field(default_factory=dict)
    #: Per-document breakdown (name/type/size/chunks/status), capped at
    #: :data:`MAX_DOCUMENT_REPORTS`; ``documents_reported`` is the true total.
    documents: list[DocumentReport] = field(default_factory=list)
    documents_reported: int = 0

    def bump(self, dc: DataClass) -> None:
        self.data_class_counts[dc] = self.data_class_counts.get(dc, 0) + 1

    def add_document(self, report: DocumentReport) -> None:
        self.documents_reported += 1
        if len(self.documents) < MAX_DOCUMENT_REPORTS:
            self.documents.append(report)


def _parse_body(body: str, body_mime: str, source_url: str | None) -> list:
    mime = body_mime.lower().strip()
    if mime == "text/html":
        return parse_html(body, source_url=source_url)
    if mime in {"text/markdown", "text/x-markdown"}:
        return parse_markdown(body, source_url=source_url)
    if mime == "text/plain":
        return parse_text(body, source_url=source_url)
    raise ValueError(f"unsupported body_mime for ingestion: {body_mime!r}")


def _citation_for(
    record: IngestedRecord,
    *,
    section: str | None,
) -> Citation:
    fields = record.citation_fields or {}
    url = str(fields.get("url", "") or "")
    title = str(fields.get("title", "") or "")
    updated_at = fields.get("updated_at")
    return Citation(
        url=url or f"cf://{record.connector}/{record.corpus}/{record.doc_id}",
        title=title or record.doc_id,
        section=section,
        updated_at=updated_at,  # pydantic coerces str/datetime; None passes through
        source_connector=record.connector,
        source_version=record.connector_version,
    )


@dataclass(slots=True)
class _RecordResult:
    """Per-record outcome of the pure prepare stage (no I/O performed yet).

    Merged into the shared :class:`WorkflowOutcome` in **page order** so the
    aggregate is identical regardless of how many records were prepared
    concurrently — concurrency is an execution detail, never observable.
    """

    #: Recognised but not parseable (binary/unsupported ``body_mime``).
    skipped: bool = False
    #: Human-readable reason for a skip/empty (for per-document observability).
    reason: str | None = None
    #: Reached the upsert stage (parsed + chunked). Empty parse/chunk → False.
    reached_upsert: bool = False
    #: The document to (idempotently) write; ``None`` unless ``reached_upsert``.
    upsert: DocumentUpsert | None = None
    #: Sensitivity classification (bumped once per document into the histogram).
    data_class: DataClass | None = None
    chunks_refused: int = 0
    refused_reasons: list[str] = field(default_factory=list)
    cursor_value: str | None = None


def _prepare_record(
    record: IngestedRecord,
    *,
    spec: IngestionSpec,
    sensitivity_config: SensitivityConfig,
    dlp_profile: DlpProfile,
    dlp_scanner: Scanner,
) -> _RecordResult:
    """Parse → chunk → classify → DLP a single record. Pure (no I/O).

    Returns everything the caller needs to (a) batch the surviving chunks for
    a bulk upsert and (b) merge counters deterministically. Kept side-effect
    free so it is safe to fan out with bounded concurrency and so the result
    is trivially unit-testable.
    """
    # 0. Binary / unsupported content-type: recognised but not parseable
    # (e.g. an S3 image or archive). Flag it and move on — never feed the parser
    # garbage, never fail the run. The page-level cursor still advances so it
    # is not re-scanned.
    if not is_parseable(record.body_mime):
        return _RecordResult(skipped=True, reason="unsupported/binary content-type")

    # 1. Parse. Extractable binary (PDF/DOCX) is decoded from ``body_bytes``
    # into plain text first, then parsed like any text body. A missing or
    # undecodable payload is a *skip* (recognised, not chunked) — a single bad
    # document never fails the whole backfill.
    citation_url = record.citation_fields.get("url") if record.citation_fields else None
    source_url = str(citation_url) if citation_url else None
    if requires_bytes(record.body_mime):
        if not record.body_bytes:
            return _RecordResult(skipped=True, reason="no bytes to extract")
        try:
            text = extract_text(record.body_mime, record.body_bytes)
        except ExtractionError as exc:
            return _RecordResult(skipped=True, reason=f"extract failed: {exc}")
        blocks = parse_text(text, source_url=source_url)
    else:
        blocks = _parse_body(record.body, record.body_mime, source_url=source_url)
    if not blocks:
        return _RecordResult(reason="no parseable content")

    # 2. Chunk.
    cfg = ChunkerConfig(
        chunk_tokens=spec.chunk_tokens, chunk_overlap=spec.chunk_overlap
    )
    chunks = chunk_blocks(blocks, config=cfg)
    if not chunks:
        return _RecordResult(reason="no chunks produced")

    # 3. Classify sensitivity once per record -- labels are per-document.
    # ``declared`` carries a verdict an upstream pipeline already reached
    # (P5). It matters most when that pipeline redacted the record on the way
    # here: the scan below would then find nothing, and without the earlier
    # verdict a PII document would be stored as INTERNAL. Merged as a signal,
    # so this lane can still raise the class but never lower it.
    verdict: SensitivityVerdict = classify(
        record.raw,
        record.body,
        acl_field=spec.acl_field,
        config=sensitivity_config,
        declared=record.declared_data_class,
    )

    # 4. DLP-scan each chunk. Skip refused chunks; keep the rest.
    survivors: list[IngestedChunk] = []
    refused_reasons: list[str] = []
    for chunk in chunks:
        dlp = scan_payload(chunk.text, profile=dlp_profile, scanner=dlp_scanner)
        if dlp.action == Action.REFUSE:
            refused_reasons.append(dlp.reason or "refused")
            continue
        text = dlp.redacted if dlp.action == Action.REDACT and dlp.redacted else chunk.text
        section = " / ".join(chunk.section_path) if chunk.section_path else None
        citation = _citation_for(record, section=section)
        survivors.append(
            IngestedChunk(
                tenant=record.tenant,
                corpus=record.corpus,
                doc_id=record.doc_id,
                chunk_id=f"{record.doc_id}#{chunk.order}",
                order=chunk.order,
                text=text,
                tokens=chunk.tokens,
                citation=citation,
                acl=record.acl,
                data_class=verdict.data_class,
                sensitivity_sources=verdict.sources,
            )
        )

    # 5. Stage the upsert. Even an all-refused document is staged with an
    # empty chunk set so stale content is evicted (delta correctness).
    return _RecordResult(
        reached_upsert=True,
        upsert=DocumentUpsert(
            tenant=record.tenant,
            corpus=record.corpus,
            doc_id=record.doc_id,
            chunks=tuple(survivors),
        ),
        data_class=verdict.data_class,
        chunks_refused=len(refused_reasons),
        refused_reasons=refused_reasons,
        cursor_value=record.cursor_value,
    )


async def _prepare_page(
    records: Sequence[IngestedRecord],
    *,
    spec: IngestionSpec,
    sensitivity_config: SensitivityConfig,
    dlp_profile: DlpProfile,
    dlp_scanner: Scanner,
    max_concurrency: int,
) -> list[_RecordResult]:
    """Prepare every record in a page, up to ``max_concurrency`` at once.

    ``asyncio.gather`` preserves input order, so the returned list lines up
    with ``records`` for a deterministic merge. Each prepare is CPU work today
    (so the concurrency ceiling mainly future-proofs an async parser), but the
    structure lets a record's work overlap should any step become I/O-bound.
    """
    if not records:
        return []

    def _prep(rec: IngestedRecord) -> _RecordResult:
        return _prepare_record(
            rec,
            spec=spec,
            sensitivity_config=sensitivity_config,
            dlp_profile=dlp_profile,
            dlp_scanner=dlp_scanner,
        )

    if max_concurrency <= 1 or len(records) == 1:
        # Deterministic sequential path (used by tests). Still offloaded to a
        # worker thread so heavy CPU (e.g. extracting a large PDF) never blocks
        # the event loop — critical under Temporal, where a blocked loop can't
        # send activity heartbeats and the run is killed as unresponsive.
        return [await asyncio.to_thread(_prep, rec) for rec in records]

    sem = asyncio.Semaphore(max_concurrency)

    async def _one(rec: IngestedRecord) -> _RecordResult:
        async with sem:
            # ``to_thread`` frees the loop so a page of big binaries prepares in
            # parallel *and* the activity keeps heartbeating (A-P4 + A-P1).
            return await asyncio.to_thread(_prep, rec)

    return list(await asyncio.gather(*(_one(rec) for rec in records)))


async def _flush_upserts(
    memory: EnterpriseMemoryPort,
    documents: Sequence[DocumentUpsert],
    *,
    batch_size: int,
    max_concurrency: int,
) -> None:
    """Write staged documents to Enterprise Memory in bounded, batched flushes.

    Groups documents into ``batch_size`` batches and issues up to
    ``max_concurrency`` batches concurrently — this is where the real
    (network-bound) throughput win lives: many embed+write round-trips in
    flight at once, each amortised over a batch of documents.
    """
    if not documents:
        return
    batches = [
        documents[i : i + batch_size] for i in range(0, len(documents), batch_size)
    ]
    if max_concurrency <= 1 or len(batches) == 1:
        for batch in batches:
            await memory.upsert_batch(batch)
        return

    sem = asyncio.Semaphore(max_concurrency)

    async def _one(batch: Sequence[DocumentUpsert]) -> None:
        async with sem:
            await memory.upsert_batch(batch)

    await asyncio.gather(*(_one(batch) for batch in batches))


def _document_size(record: IngestedRecord) -> int:
    """Best-effort source size for observability (bytes on the wire)."""
    if record.body_bytes:
        return len(record.body_bytes)
    return len(record.body.encode("utf-8", errors="ignore"))


def _merge_page(
    outcome: WorkflowOutcome,
    records: Sequence[IngestedRecord],
    results: Sequence[_RecordResult],
) -> None:
    """Fold prepared per-record results into the run outcome, in page order.

    Deterministic: refusal-reason order and every counter match what the old
    strictly-sequential loop produced, so concurrency stays invisible. Also
    records a per-document :class:`DocumentReport` (and logs a structured line)
    so a run is inspectable per source file — name, type, size, chunks, status.
    ``records`` and ``results`` line up positionally (``_prepare_page`` preserves
    input order).
    """
    for record, r in zip(records, results, strict=True):
        chunks = len(r.upsert.chunks) if r.upsert is not None else 0
        if r.skipped:
            outcome.documents_skipped += 1
            status, reason = DOC_SKIPPED, r.reason
        elif not r.reached_upsert:
            # Recognised text but produced nothing to store (empty/whitespace).
            status, reason = DOC_EMPTY, r.reason
        else:
            if r.data_class is not None:
                outcome.bump(r.data_class)
            outcome.chunks_refused += r.chunks_refused
            outcome.refused_reasons.extend(r.refused_reasons)
            upsert = r.upsert
            if upsert is not None:
                outcome.chunks_upserted += len(upsert.chunks)
            outcome.documents_seen += 1
            if chunks == 0 and r.chunks_refused > 0:
                status, reason = DOC_REFUSED, "all chunks refused by DLP"
            else:
                status, reason = DOC_CHUNKED, None
            if r.cursor_value is not None:
                # Cursor is monotonically increasing per manifest contract; the
                # workflow persists the max value seen so far.
                prior = outcome.last_cursor
                if prior is None or r.cursor_value > prior:
                    outcome.last_cursor = r.cursor_value

        size = _document_size(record)
        outcome.add_document(
            DocumentReport(
                doc_id=record.doc_id,
                body_mime=record.body_mime,
                size_bytes=size,
                chunks=chunks,
                status=status,
                refused=r.chunks_refused,
                reason=reason,
            )
        )
        log.info(
            "ingest doc doc_id=%s type=%s size=%d chunks=%d status=%s%s",
            record.doc_id,
            record.body_mime,
            size,
            chunks,
            status,
            f" reason={reason}" if reason else "",
        )


async def _run(
    source: Source,
    *,
    since: str | None,
    spec: IngestionSpec,
    memory: EnterpriseMemoryPort,
    sensitivity_config: SensitivityConfig,
    dlp_profile: DlpProfile,
    dlp_scanner: Scanner,
    on_page: Callable[[str | None], None] | None = None,
    tuning: IngestTuning | None = None,
) -> WorkflowOutcome:
    """Drive the source page-by-page through the pipeline (A-P4 throughput).

    Within each page, records are prepared with bounded concurrency and their
    surviving chunks flushed to Enterprise Memory in batches (bounded by
    ``tuning``). Pages remain strictly sequential and the cursor is only
    advanced **after** a page's upserts have all succeeded, so memory stays
    bounded to one page and crash-resume semantics are unchanged (a mid-page
    crash re-processes the whole page, which is safe via idempotent upsert).

    ``on_page`` — when provided — is invoked once per completed page with
    the current durable cursor (``outcome.last_cursor``). The Temporal
    activity passes ``activity.heartbeat`` here so a long backfill both
    heartbeats liveness and records a resume point at every page boundary
    (A-P1). It is intentionally a plain (non-async) callable to match
    ``temporalio``'s synchronous ``activity.heartbeat``; a hiccup in the
    callback must never corrupt ingestion, so failures are swallowed.
    """
    tuning = tuning or IngestTuning()
    outcome = WorkflowOutcome(last_cursor=since)
    async for page in source.pages(since=since):
        results = await _prepare_page(
            page.records,
            spec=spec,
            sensitivity_config=sensitivity_config,
            dlp_profile=dlp_profile,
            dlp_scanner=dlp_scanner,
            max_concurrency=tuning.max_concurrency,
        )
        # Flush before counting so counters reflect only durably-written docs:
        # a flush failure raises out of the run (as the per-record upsert did
        # before), leaving the page's counters unrecorded.
        docs = [r.upsert for r in results if r.reached_upsert and r.upsert is not None]
        await _flush_upserts(
            memory,
            docs,
            batch_size=tuning.upsert_batch_size,
            max_concurrency=tuning.max_concurrency,
        )
        _merge_page(outcome, page.records, results)
        if page.next_cursor is not None:
            outcome.last_cursor = page.next_cursor
        if on_page is not None:
            # Heartbeat is best-effort: a hiccup must never corrupt ingestion.
            with contextlib.suppress(Exception):  # pragma: no cover
                on_page(outcome.last_cursor)
    return outcome


async def backfill_workflow(
    source: Source,
    *,
    spec: IngestionSpec,
    memory: EnterpriseMemoryPort,
    sensitivity_config: SensitivityConfig | None = None,
    dlp_profile: DlpProfile | None = None,
    dlp_scanner: Scanner | None = None,
    tuning: IngestTuning | None = None,
) -> WorkflowOutcome:
    """Full-corpus backfill: paginate from the start."""

    resolved_sensitivity = sensitivity_config or SensitivityConfig(
        default=spec.sensitivity_default
    )
    return await _run(
        source,
        since=None,
        spec=spec,
        memory=memory,
        sensitivity_config=resolved_sensitivity,
        dlp_profile=dlp_profile or PROFILE_STRICT,
        dlp_scanner=dlp_scanner or RegexScanner(),
        tuning=tuning,
    )


async def delta_workflow(
    source: Source,
    *,
    spec: IngestionSpec,
    memory: EnterpriseMemoryPort,
    since: str,
    sensitivity_config: SensitivityConfig | None = None,
    dlp_profile: DlpProfile | None = None,
    dlp_scanner: Scanner | None = None,
    tuning: IngestTuning | None = None,
) -> WorkflowOutcome:
    """Delta pass: paginate everything strictly after *since*."""

    if not since:
        raise ValueError("delta_workflow requires a non-empty 'since' cursor")
    resolved_sensitivity = sensitivity_config or SensitivityConfig(
        default=spec.sensitivity_default
    )
    return await _run(
        source,
        since=since,
        spec=spec,
        memory=memory,
        sensitivity_config=resolved_sensitivity,
        dlp_profile=dlp_profile or PROFILE_STRICT,
        dlp_scanner=dlp_scanner or RegexScanner(),
        tuning=tuning,
    )


class Ingestor:
    """Thin runner that owns the ``since`` cursor across runs.

    Real deployments will replace this with a Temporal-backed runner
    that persists the cursor via a workflow query. Tests use this
    directly.
    """

    def __init__(
        self,
        *,
        spec: IngestionSpec,
        memory: EnterpriseMemoryPort,
        sensitivity_config: SensitivityConfig | None = None,
        dlp_profile: DlpProfile | None = None,
        dlp_scanner: Scanner | None = None,
        tuning: IngestTuning | None = None,
    ) -> None:
        self._spec = spec
        self._memory = memory
        self._sensitivity_config = sensitivity_config
        self._dlp_profile = dlp_profile
        self._dlp_scanner = dlp_scanner
        self._tuning = tuning
        self._cursor: str | None = None

    @property
    def cursor(self) -> str | None:
        return self._cursor

    async def backfill(self, source: Source) -> WorkflowOutcome:
        outcome = await backfill_workflow(
            source,
            spec=self._spec,
            memory=self._memory,
            sensitivity_config=self._sensitivity_config,
            dlp_profile=self._dlp_profile,
            dlp_scanner=self._dlp_scanner,
            tuning=self._tuning,
        )
        self._cursor = outcome.last_cursor
        return outcome

    async def delta(self, source: Source) -> WorkflowOutcome:
        if self._cursor is None:
            raise RuntimeError(
                "Ingestor.delta requires a prior backfill (or explicit cursor)"
            )
        outcome = await delta_workflow(
            source,
            spec=self._spec,
            memory=self._memory,
            since=self._cursor,
            sensitivity_config=self._sensitivity_config,
            dlp_profile=self._dlp_profile,
            dlp_scanner=self._dlp_scanner,
            tuning=self._tuning,
        )
        if outcome.last_cursor is not None:
            self._cursor = outcome.last_cursor
        return outcome


__all__ = [
    "DEFAULT_MAX_CONCURRENCY",
    "DEFAULT_UPSERT_BATCH_SIZE",
    "IngestTuning",
    "Ingestor",
    "WorkflowOutcome",
    "backfill_workflow",
    "delta_workflow",
    "workflow_id",
]
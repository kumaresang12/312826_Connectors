"""Durable ingestion core (A-P1).

This module is **wire-free** — it depends on nothing beyond the pipeline's
existing deps (``cf_core`` / ``cf_parse`` / ``cf_dlp`` / ``pydantic``). It
defines the *serializable* request/result the Temporal workflow hands across
the activity boundary, the worker-held :class:`IngestionRegistry` that maps a
corpus to its ``Source`` factory + spec, and :func:`run_ingestion` — the pure
async driver both the Temporal activity **and** the in-process fallback share.

Why this split (see docs/planning/production_implementation.md §A-P1): Temporal
workflows must be deterministic and activities receive only serializable
arguments. Non-serializable objects (``Source``, ``EnterpriseMemoryPort``,
``Scanner``) therefore live in a **registry inside the worker process**; the
workflow passes a small :class:`IngestRequest`, the activity resolves the
registry and calls :func:`run_ingestion`. Keeping ``run_ingestion`` free of any
``temporalio`` import means it runs (and is unit-tested) offline, and the
existing :class:`ingestion.Ingestor` stays a hard fallback for deployments that
don't operate a Temporal server.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal, Protocol, runtime_checkable

from cf_core.ingestion import IngestionSpec
from cf_dlp import RegexScanner, Scanner
from cf_dlp.profiles import PROFILE_STRICT, DlpProfile
from cf_parse import SensitivityConfig
from pydantic import BaseModel, ConfigDict, Field

from ingestion.memory import EnterpriseMemoryPort
from ingestion.source import Source
from ingestion.workflow import (
    IngestTuning,
    WorkflowOutcome,
    _run,
    workflow_id,
)

#: ``auto`` is a scheduler-friendly mode: the activity resolves it to a concrete
#: ``backfill`` (no prior cursor) or ``delta`` (resume from the last succeeded
#: run's cursor) at run time. A single Temporal Schedule can therefore always
#: submit ``auto`` and get "full load first, incremental thereafter" for free.
IngestMode = Literal["backfill", "delta", "auto"]


class IngestRequest(BaseModel):
    """Serializable ingestion request — the Temporal workflow argument.

    Carries only primitives so it round-trips cleanly across the workflow /
    activity boundary. The deterministic :func:`ingestion.workflow.workflow_id`
    (``ingest.{tenant}.{connector}.{corpus}``) is used as the Temporal workflow
    id so a restart resumes the *same* run rather than starting a new one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    connector_version: str = Field(..., min_length=1)
    corpus: str = Field(..., min_length=1)
    mode: IngestMode = "backfill"
    #: Delta start cursor. Ignored for ``backfill`` (which starts from the
    #: beginning); required for ``delta``.
    since: str | None = None
    #: Optional override for the activity heartbeat timeout (seconds). A dead
    #: worker is detected — and the activity retried, resuming from the last
    #: heartbeated page cursor — only after this elapses. Defaults to
    #: :data:`DEFAULT_HEARTBEAT_TIMEOUT_SECONDS` when unset; a small value
    #: makes a crash-and-resume demo snappy without touching the safe default.
    heartbeat_timeout_seconds: int | None = Field(default=None, ge=1)

    def temporal_id(self) -> str:
        return workflow_id(
            tenant=self.tenant, connector=self.connector, corpus=self.corpus
        )


class DocumentReportOut(BaseModel):
    """Per-document breakdown surfaced on the run result (observability).

    One entry per source file: its id/name, MIME type, byte size, chunk count,
    terminal status (``chunked`` / ``skipped`` / ``empty`` / ``refused``), and a
    human reason when it was not chunked.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: str
    body_mime: str
    size_bytes: int
    chunks: int
    status: str
    refused: int = 0
    reason: str | None = None


class IngestResult(BaseModel):
    """Serializable outcome returned by the activity / workflow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    documents_seen: int = 0
    #: Records recognised but skipped as binary/unsupported (see workflow).
    documents_skipped: int = 0
    chunks_upserted: int = 0
    chunks_refused: int = 0
    last_cursor: str | None = None
    refused_reasons: list[str] = Field(default_factory=list)
    #: ``DataClass`` histogram with string keys (the enum is not JSON-native).
    data_class_counts: dict[str, int] = Field(default_factory=dict)
    #: True total documents seen this run (may exceed ``len(documents)``, which
    #: is capped at ``workflow.MAX_DOCUMENT_REPORTS`` to bound the envelope).
    documents_reported: int = 0
    #: Per-document breakdown (name/type/size/chunks/status) — see above.
    documents: list[DocumentReportOut] = Field(default_factory=list)

    @classmethod
    def from_outcome(cls, outcome: WorkflowOutcome) -> IngestResult:
        return cls(
            documents_seen=outcome.documents_seen,
            documents_skipped=outcome.documents_skipped,
            chunks_upserted=outcome.chunks_upserted,
            chunks_refused=outcome.chunks_refused,
            last_cursor=outcome.last_cursor,
            refused_reasons=list(outcome.refused_reasons),
            data_class_counts={
                getattr(dc, "value", str(dc)): n
                for dc, n in outcome.data_class_counts.items()
            },
            documents_reported=outcome.documents_reported,
            documents=[
                DocumentReportOut(
                    doc_id=d.doc_id,
                    body_mime=d.body_mime,
                    size_bytes=d.size_bytes,
                    chunks=d.chunks,
                    status=d.status,
                    refused=d.refused,
                    reason=d.reason,
                )
                for d in outcome.documents
            ],
        )


@runtime_checkable
class SourceProvider(Protocol):
    """Builds a :class:`Source` for an :class:`IngestRequest`.

    Implemented per connector/corpus and registered in the worker's
    :class:`IngestionRegistry`. ``build`` is synchronous and side-effect-light
    (it wires a client); the actual I/O happens lazily in ``Source.pages``.
    """

    def build(self, request: IngestRequest) -> Source: ...


class RegistryEntry(BaseModel):
    """One registered corpus: how to build its source + how to process it."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    provider: SourceProvider
    spec: IngestionSpec
    sensitivity_config: SensitivityConfig | None = None
    dlp_profile: DlpProfile | None = None
    dlp_scanner: Scanner | None = None


class IngestionRegistry:
    """Worker-process map of ``(connector, corpus) -> RegistryEntry``.

    Deliberately **not** serializable — it holds live ``Source`` providers and
    the shared :class:`EnterpriseMemoryPort`. The Temporal activity closes over
    an instance of this; the workflow never sees it.
    """

    def __init__(self, *, memory: EnterpriseMemoryPort) -> None:
        self._memory = memory
        self._entries: dict[tuple[str, str], RegistryEntry] = {}

    @property
    def memory(self) -> EnterpriseMemoryPort:
        return self._memory

    def register(
        self,
        *,
        connector: str,
        corpus: str,
        provider: SourceProvider,
        spec: IngestionSpec,
        sensitivity_config: SensitivityConfig | None = None,
        dlp_profile: DlpProfile | None = None,
        dlp_scanner: Scanner | None = None,
    ) -> None:
        self._entries[(connector, corpus)] = RegistryEntry(
            provider=provider,
            spec=spec,
            sensitivity_config=sensitivity_config,
            dlp_profile=dlp_profile,
            dlp_scanner=dlp_scanner,
        )

    def resolve(self, connector: str, corpus: str) -> RegistryEntry:
        try:
            return self._entries[(connector, corpus)]
        except KeyError as exc:
            raise KeyError(
                f"no ingestion source registered for connector={connector!r} "
                f"corpus={corpus!r}"
            ) from exc


def resolve_auto(request: IngestRequest, latest_cursor: str | None) -> IngestRequest:
    """Lower an ``auto`` request to a concrete ``backfill`` / ``delta``.

    Pure (no I/O) so it is unit-tested offline; the caller (the Temporal
    activity) fetches ``latest_cursor`` from the run store first. A truthy
    cursor becomes a ``delta`` resuming from it; otherwise a fresh ``backfill``.
    Non-``auto`` requests pass through unchanged so the fallback / manual paths
    are unaffected.
    """
    if request.mode != "auto":
        return request
    if latest_cursor:
        return request.model_copy(
            update={"mode": "delta", "since": latest_cursor}
        )
    return request.model_copy(update={"mode": "backfill", "since": None})


def _effective_since(request: IngestRequest, resume_cursor: str | None) -> str | None:
    """Resolve the cursor to start from.

    A ``resume_cursor`` (from a Temporal heartbeat after a worker crash) always
    wins — it's the last durably-checkpointed page. Otherwise a backfill starts
    from the beginning and a delta starts from ``request.since``.
    """
    if resume_cursor is not None:
        return resume_cursor
    if request.mode == "backfill":
        return None
    if not request.since:
        raise ValueError("delta ingestion requires a non-empty 'since' cursor")
    return request.since


async def run_ingestion(
    registry: IngestionRegistry,
    request: IngestRequest,
    *,
    resume_cursor: str | None = None,
    on_page: Callable[[str | None], None] | None = None,
    tuning: IngestTuning | None = None,
) -> IngestResult:
    """Pure async driver shared by the Temporal activity and the fallback.

    ``on_page`` is an optional ``Callable[[str | None], None]`` invoked at each
    page boundary with the current cursor — the Temporal activity passes
    ``activity.heartbeat`` so the run is both liveness-heartbeated and
    resumable from the last page after a crash.

    ``tuning`` (A-P4) bounds per-page prepare concurrency and the embed/upsert
    batch size; ``None`` uses :class:`~ingestion.workflow.IngestTuning`
    defaults.
    """
    # Defensive lower: the Temporal activity normally resolves ``auto`` (with a
    # cursor from the run store) before calling us. If an ``auto`` still arrives
    # here — e.g. via the credential-free fallback path — treat it as a fresh
    # backfill so the pure driver never has to know about the mode.
    request = resolve_auto(request, None)
    entry = registry.resolve(request.connector, request.corpus)
    source = entry.provider.build(request)
    since = _effective_since(request, resume_cursor)
    sensitivity = entry.sensitivity_config or SensitivityConfig(
        default=entry.spec.sensitivity_default
    )
    outcome = await _run(
        source,
        since=since,
        spec=entry.spec,
        memory=registry.memory,
        sensitivity_config=sensitivity,
        dlp_profile=entry.dlp_profile or PROFILE_STRICT,
        dlp_scanner=entry.dlp_scanner or RegexScanner(),
        on_page=on_page,
        tuning=tuning,
    )
    return IngestResult.from_outcome(outcome)


__all__ = [
    "IngestMode",
    "IngestRequest",
    "IngestResult",
    "IngestTuning",
    "IngestionRegistry",
    "RegistryEntry",
    "SourceProvider",
    "resolve_auto",
    "run_ingestion",
]

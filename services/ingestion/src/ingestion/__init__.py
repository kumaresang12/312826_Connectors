"""Public surface of the ingestion service.

The service exposes:

* :class:`IngestedRecord` / :class:`IngestedChunk` -- wire types the
  Temporal activity boundary hands between stages.
* :class:`Source` -- protocol connectors implement.
* :class:`EnterpriseMemoryPort` -- protocol the vector-store side
  implements.
* :class:`Ingestor` -- the in-process runner used by tests and by the
  future Temporal adapter.
* :func:`backfill_workflow`, :func:`delta_workflow` -- the plain
  async functions the runner drives.
* :func:`workflow_id` -- deterministic id per roadmap.
* :class:`AclScope` -- normalised ACL principal set + intersection
  helper for query-time enforcement.
* :func:`build_memory` -- env-driven selection of the memory backend the
  lane writes to (``inmemory`` default, ``cognee`` for the knowledge
  graph). See ``docs/connectors/sink_webhook.md``.
"""

from __future__ import annotations

from ingestion.acl import AclScope, principals_intersect
from ingestion.durable import (
    DocumentReportOut,
    IngestionRegistry,
    IngestRequest,
    IngestResult,
    IngestTuning,
    SourceProvider,
    run_ingestion,
)
from ingestion.extract import ExtractionError, extract_text
from ingestion.memory import (
    DocumentUpsert,
    EnterpriseMemoryPort,
    InMemoryEnterpriseMemory,
)
from ingestion.memory_backend import backend_name, build_memory, describe_backend
from ingestion.record import Citation, IngestedChunk, IngestedRecord
from ingestion.source import Page, Source
from ingestion.workflow import (
    DocumentReport,
    Ingestor,
    WorkflowOutcome,
    backfill_workflow,
    delta_workflow,
    workflow_id,
)

__all__ = [
    "AclScope",
    "Citation",
    "DocumentReport",
    "DocumentReportOut",
    "DocumentUpsert",
    "EnterpriseMemoryPort",
    "ExtractionError",
    "InMemoryEnterpriseMemory",
    "IngestRequest",
    "IngestResult",
    "IngestTuning",
    "IngestedChunk",
    "IngestedRecord",
    "IngestionRegistry",
    "Ingestor",
    "Page",
    "Source",
    "SourceProvider",
    "WorkflowOutcome",
    "backend_name",
    "backfill_workflow",
    "build_memory",
    "delta_workflow",
    "describe_backend",
    "extract_text",
    "principals_intersect",
    "run_ingestion",
    "workflow_id",
]

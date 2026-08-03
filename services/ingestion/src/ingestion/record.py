"""Wire types the ingestion pipeline hands between stages.

An :class:`IngestedRecord` is what a :class:`ingestion.source.Source`
yields; the workflow parses, chunks, classifies, DLP-scans, and
emits one :class:`IngestedChunk` per chunk into Enterprise Memory.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from cf_core.residency import DataClass
from pydantic import BaseModel, ConfigDict, Field

from ingestion.acl import AclScope


class Citation(BaseModel):
    """Stable pointer back to the source document.

    All fields are populated by the ingestion workflow from the
    source record + manifest ``CitationSpec``. The retrieval side
    passes this through verbatim to the caller so agents can cite
    every claim.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    section: str | None = None
    updated_at: datetime | None = None
    source_connector: str = Field(..., min_length=1)
    source_version: str = Field(..., min_length=1)


class IngestedRecord(BaseModel):
    """One raw document from a :class:`Source`.

    The workflow consumes this, parses ``body`` per ``body_mime``,
    chunks it, and emits one :class:`IngestedChunk` per chunk.
    ``raw`` is the source's untouched record dict -- kept so the
    classifier can key off arbitrary source labels
    (``kb_knowledge_base``, ``sensitivity``, ...).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: str = Field(..., min_length=1)
    connector: str = Field(..., min_length=1)
    connector_version: str = Field(..., min_length=1)
    corpus: str = Field(..., min_length=1)
    doc_id: str = Field(
        ...,
        min_length=1,
        description=(
            "Stable per-corpus identifier for this document. Used as "
            "the primary key when upserting into Enterprise Memory so "
            "delta re-ingestion replaces prior chunks."
        ),
    )
    body: str
    body_mime: str = "text/html"
    body_bytes: bytes | None = Field(
        default=None,
        description=(
            "Raw document bytes for a binary-but-extractable ``body_mime`` "
            "(PDF/DOCX). Set by the connector→ingestion adapter (base64-decoded "
            "from the source record) when :func:`ingestion.mime.requires_bytes` "
            "is true; the workflow extracts text from these instead of ``body``. "
            "``None`` for text records, whose content lives in ``body``."
        ),
    )
    cursor_value: str | None = Field(
        default=None,
        description=(
            "Value of the manifest's ``cursor_field`` for this record. "
            "The workflow forwards the max seen value as the new "
            "cursor checkpoint after a page completes."
        ),
    )
    acl: AclScope = Field(default_factory=AclScope)
    citation_fields: Mapping[str, Any] = Field(
        default_factory=dict,
        description=(
            "Already-extracted citation payload (url/title/updated_at "
            "resolved per the manifest ``CitationSpec``). Kept "
            "separate from ``raw`` so downstream stages don't need to "
            "know source-specific field names."
        ),
    )
    raw: Mapping[str, Any] = Field(
        default_factory=dict,
        description=(
            "Untouched source record -- the classifier reads labels "
            "off this dict."
        ),
    )
    declared_data_class: DataClass | None = Field(
        default=None,
        description=(
            "A sensitivity verdict an upstream stage already reached, passed "
            "to :func:`cf_parse.classify` as an extra signal (strictest "
            "wins). Set when a pipeline's ``classify`` step ran before its "
            "``dlp`` step redacted the evidence, so this lane cannot "
            "re-derive the class from the body it receives "
            "(docs/connectors/pipelines.md P5). ``None`` for the Temporal "
            "lane, which sees unredacted records and classifies them itself."
        ),
    )


class IngestedChunk(BaseModel):
    """One chunk ready for embedding + upsert into Enterprise Memory.

    Carries everything the retrieval side needs:

    * ``text`` and ``tokens`` for embedding.
    * ``citation`` for the human-readable pointer.
    * ``acl`` for query-time enforcement.
    * ``data_class`` -- the sensitivity verdict for policy filtering.
    * ``sensitivity_sources`` -- the audit trail
      (``header:sensitivity``, ``dlp:regex``, ...).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant: str = Field(..., min_length=1)
    corpus: str = Field(..., min_length=1)
    doc_id: str = Field(..., min_length=1)
    chunk_id: str = Field(..., min_length=1)
    order: int = Field(..., ge=0)

    text: str
    tokens: int = Field(..., ge=0)

    citation: Citation
    acl: AclScope
    data_class: DataClass
    sensitivity_sources: tuple[str, ...] = ()


__all__ = ["Citation", "IngestedChunk", "IngestedRecord"]

"""Manifest ``ingestion`` block — the per-connector Enterprise Memory contract.

Introduced by Phase 13. The block is entirely optional: connectors that
do not feed Enterprise Memory omit it and the ingestion service simply
never enqueues a workflow for them.

Design references
-----------------
* ``docs/planning/phased_implementation.md`` §"Phase 13": layout-aware chunking
  (default 384/64), sensitivity classifier, ACL capture, citation
  metadata.
* ``docs/connectors-requirement/connector_build_requirements.md``
  per-connector "Ingestion:" blocks (e.g. ServiceNow ``kb_knowledge``:
  cursor on ``sys_updated_on``, body = ``text``, ACL field
  ``kb_knowledge_base``, sensitivity default ``internal``).

Everything here maps 1:1 onto those doc-level statements. The
ingestion service (``services/ingestion``) is the one authoritative
consumer.
"""

from __future__ import annotations

from pydantic import Field, field_validator

from cf_core._base import CFModel
from cf_core.residency import DataClass


class CitationSpec(CFModel):
    """Names of source-record fields that feed a chunk's citation.

    Every embedded chunk carries a stable pointer back to the source
    document so retrieval-time responses can cite it. The field names
    here are looked up on the *source* record after normalisation --
    the manifest declares which fields the connector's discover() /
    execute() will populate.
    """

    url: str = Field(
        default="url",
        min_length=1,
        description="Source record field that holds the canonical URL.",
    )
    title: str = Field(
        default="title",
        min_length=1,
        description="Source record field that holds the document title.",
    )
    updated_at: str = Field(
        default="updated_at",
        min_length=1,
        description="Source record field carrying the last-modified timestamp.",
    )
    # ``section`` is derived from the parser's ``section_path`` -- there
    # is no per-record field for it -- so it's intentionally not listed
    # here; the ingestion service always emits it from the chunker.


class IngestionSpec(CFModel):
    """Per-source Enterprise Memory ingestion contract.

    A connector that wants Enterprise Memory to ingest a corpus of
    documents declares one :class:`IngestionSpec` per corpus. The
    ingestion workflow id is
    ``ingest.{tenant}.{connector}.{corpus}`` (see roadmap).
    """

    corpus: str = Field(
        ...,
        pattern=r"^[a-z][a-z0-9_\-]{0,62}[a-z0-9]$",
        description=(
            "Corpus name unique within the connector; forms part of "
            "the ingestion workflow id."
        ),
    )
    capability: str = Field(
        ...,
        min_length=1,
        description=(
            "Name of the connector Capability the ingestion workflow "
            "invokes to page through the corpus. Typically a Read "
            "capability such as ``list_kb_articles``."
        ),
    )
    cursor_field: str = Field(
        ...,
        min_length=1,
        description=(
            "Source-record field the delta workflow uses as its "
            "monotonic cursor, e.g. ``sys_updated_on`` for ServiceNow "
            "``kb_knowledge``."
        ),
    )
    doc_id_field: str = Field(
        default="id",
        min_length=1,
        description=(
            "Source-record field that yields the stable per-document id "
            "(the delta-upsert key), e.g. ``sys_id`` for ServiceNow. "
            "Defaults to ``id``; when the field is absent on a record the "
            "ingestion adapter falls back to a corpus+cursor synthetic id."
        ),
    )
    body_field: str = Field(
        default="body",
        min_length=1,
        description=(
            "Source-record field holding the document body that the "
            "parser and chunker operate on."
        ),
    )
    body_mime: str = Field(
        default="text/html",
        description=(
            "MIME type of ``body_field`` content; drives parser "
            "selection (``text/html`` -> cf_parse.html, ``text/plain`` "
            "-> cf_parse.text, ``text/markdown`` -> "
            "cf_parse.parse_markdown). Used as the fallback when "
            "``mime_field`` is unset or absent on a record."
        ),
    )
    mime_field: str | None = Field(
        default=None,
        description=(
            "Optional source-record field carrying the per-document MIME "
            "type (e.g. S3's ``content_type``). When set and present, the "
            "ingestion adapter normalises it to a supported parser MIME "
            "(html/markdown/plain) per record; a binary/unsupported type is "
            "flagged and skipped (no chunks) instead of failing the run. "
            "``None`` means 'every record uses the static ``body_mime``'."
        ),
    )
    fetch_capability: str | None = Field(
        default=None,
        description=(
            "Optional capability that returns a *single* document's bytes on "
            "demand, e.g. S3's ``get_object``. Declaring it lets a consumer "
            "that received only metadata (an event carrying no bodies) fetch "
            "the content itself instead of requiring the producing run to "
            "carry it. The capability is invoked with "
            "``{doc_id_field: <doc id>, 'max_bytes': <cap>}``, so it must "
            "accept the same field name ``doc_id_field`` names. ``None`` means "
            "'bodies only ever arrive with the record'."
        ),
    )
    fetch_body_field: str = Field(
        default="body_base64",
        min_length=1,
        description=(
            "Field on ``fetch_capability``'s record holding the document's "
            "base64-encoded bytes. Separate from ``body_field`` because a "
            "single-document read usually returns raw bytes for *any* type, "
            "while the paging capability's ``body_field`` may hold decoded "
            "text."
        ),
    )
    chunk_tokens: int = Field(
        default=384,
        ge=1,
        description="Token budget per chunk. Default 384 per roadmap.",
    )
    chunk_overlap: int = Field(
        default=64,
        ge=0,
        description="Token overlap between adjacent chunks. Default 64.",
    )
    acl_field: str | None = Field(
        default=None,
        description=(
            "Source-record field naming the ACL scope for query-time "
            "enforcement (e.g. ``kb_knowledge_base`` for ServiceNow, "
            "``site_permissions`` for SharePoint). ``None`` means "
            "'no per-document ACL -- inherit tenant scope only'."
        ),
    )
    sensitivity_default: DataClass = Field(
        default=DataClass.INTERNAL,
        description=(
            "Fallback :class:`DataClass` when the source neither "
            "labels the record nor triggers a DLP regex hit."
        ),
    )
    citation: CitationSpec = Field(
        default_factory=CitationSpec,
        description="Source-field names that populate a chunk's citation.",
    )

    @field_validator("chunk_overlap")
    @classmethod
    def _overlap_less_than_tokens(cls, value: int, info: object) -> int:
        # ``info.data`` carries already-validated fields; ``chunk_tokens``
        # has a default so it is guaranteed present here.
        data = getattr(info, "data", {}) or {}
        chunk_tokens = data.get("chunk_tokens", 384)
        if value >= chunk_tokens:
            raise ValueError(
                "chunk_overlap must be strictly less than chunk_tokens; "
                f"got overlap={value} tokens={chunk_tokens}"
            )
        return value


__all__ = ["CitationSpec", "IngestionSpec"]

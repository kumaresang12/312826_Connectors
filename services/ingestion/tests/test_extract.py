"""DOCX / PDF text extraction (ingestion.extract) + workflow integration.

Two layers:

1. **Unit** — real ``pypdf`` / ``python-docx`` round-trips: a document built
   in-memory is extracted back to its text; unsupported MIME, empty bytes, and
   corrupt payloads raise :class:`ExtractionError`.
2. **Integration** — a PDF and a DOCX record flow through ``backfill_workflow``
   and land as chunks in Enterprise Memory (proving the extract → parse → chunk
   → upsert wiring), while a corrupt PDF is *skipped* (recognised, not chunked,
   never an error).
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from cf_core import IngestionSpec
from cf_core.residency import DataClass
from ingestion import (
    AclScope,
    InMemoryEnterpriseMemory,
    Page,
    backfill_workflow,
)
from ingestion.extract import ExtractionError, extract_docx, extract_pdf, extract_text
from ingestion.mime import DOCX_MIME, PDF_MIME
from ingestion.record import IngestedRecord

# ---------------------------------------------------------------------------
# Builders — real, valid documents in memory
# ---------------------------------------------------------------------------


def _make_docx(paragraphs: list[str], *, table: list[list[str]] | None = None) -> bytes:
    from docx import Document

    document = Document()
    for para in paragraphs:
        document.add_paragraph(para)
    if table:
        t = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                t.rows[r].cells[c].text = value
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _make_pdf(lines: list[str]) -> bytes:
    """Assemble a minimal single-page PDF with extractable text.

    Offsets are computed as the file is built so the xref table is valid and
    ``pypdf`` reads it without falling back to reconstruction.
    """
    content = b"BT /F1 18 Tf 72 720 Td 16 TL\n"
    for line in lines:
        safe = line.replace("(", r"\(").replace(")", r"\)")
        content += b"(" + safe.encode("latin-1") + b") Tj T*\n"
    content += b"ET"

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(i).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref_pos = len(out)
    count = len(objects) + 1
    out += b"xref\n0 " + str(count).encode() + b"\n0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size " + str(count).encode() + b" /Root 1 0 R >>\n"
        b"startxref\n" + str(xref_pos).encode() + b"\n%%EOF"
    )
    return bytes(out)


# ---------------------------------------------------------------------------
# 1. Unit — round-trips + failure modes
# ---------------------------------------------------------------------------


def test_extract_docx_returns_paragraph_and_table_text() -> None:
    data = _make_docx(
        ["First paragraph of the memo.", "Second paragraph with detail."],
        table=[["Region", "Total"], ["EMEA", "42"]],
    )
    text = extract_docx(data)
    assert "First paragraph of the memo." in text
    assert "Second paragraph with detail." in text
    # Table rows are flattened cell-by-cell.
    assert "Region | Total" in text
    assert "EMEA | 42" in text


def test_extract_pdf_returns_text() -> None:
    data = _make_pdf(["Quarterly revenue summary", "Growth was strong"])
    text = extract_pdf(data)
    assert "Quarterly revenue summary" in text
    assert "Growth was strong" in text


def test_extract_text_dispatches_by_mime() -> None:
    pdf = _make_pdf(["dispatched via mime"])
    assert "dispatched via mime" in extract_text(PDF_MIME, pdf)
    docx = _make_docx(["docx via mime"])
    assert "docx via mime" in extract_text(DOCX_MIME, docx)


def test_extract_text_unknown_mime_raises() -> None:
    with pytest.raises(ExtractionError):
        extract_text("image/png", b"\x89PNG")


def test_extract_text_empty_bytes_raises() -> None:
    with pytest.raises(ExtractionError):
        extract_text(PDF_MIME, b"")


def test_extract_pdf_garbage_raises_extraction_error() -> None:
    with pytest.raises(ExtractionError):
        extract_pdf(b"this is definitely not a pdf")


def test_extract_docx_garbage_raises_extraction_error() -> None:
    with pytest.raises(ExtractionError):
        extract_docx(b"this is definitely not a docx")


# ---------------------------------------------------------------------------
# 2. Integration — through the workflow into Enterprise Memory
# ---------------------------------------------------------------------------


class _StaticSource:
    def __init__(self, records: list[IngestedRecord]) -> None:
        self._records = records

    async def pages(self, *, since: str | None) -> AsyncIterator[Page]:
        cursor = max((r.cursor_value or "" for r in self._records), default=None)
        yield Page(records=tuple(self._records), next_cursor=cursor)


def _spec() -> IngestionSpec:
    return IngestionSpec(
        corpus="objects",
        capability="sync_objects",
        cursor_field="last_modified",
        body_field="body",
        body_mime="text/plain",
        mime_field="content_type",
        acl_field=None,
        sensitivity_default=DataClass.INTERNAL,
    )


def _record(*, doc_id: str, mime: str, data: bytes, cursor: str) -> IngestedRecord:
    return IngestedRecord(
        tenant="acme",
        connector="aws-s3",
        connector_version="1.0.0",
        corpus="objects",
        doc_id=doc_id,
        body="",
        body_mime=mime,
        body_bytes=data,
        cursor_value=cursor,
        acl=AclScope(public=True),
        citation_fields={
            "url": f"s3://bucket/{doc_id}",
            "title": doc_id,
            "updated_at": datetime(2026, 7, 20),
        },
        raw={"content_type": mime, "last_modified": cursor},
    )


async def test_pdf_and_docx_records_are_chunked_into_memory() -> None:
    records = [
        _record(
            doc_id="userguide.pdf",
            mime=PDF_MIME,
            data=_make_pdf(["How to configure the widget", "Then save your changes"]),
            cursor="2026-07-20T06:00:00+00:00",
        ),
        _record(
            doc_id="billing.docx",
            mime=DOCX_MIME,
            data=_make_docx(["Invoice total is 1000 dollars", "Payment due in 30 days"]),
            cursor="2026-07-20T06:22:05+00:00",
        ),
    ]
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(_StaticSource(records), spec=_spec(), memory=memory)

    assert outcome.documents_seen == 2
    assert outcome.documents_skipped == 0
    assert outcome.chunks_upserted >= 2
    assert memory.document_count() == 2
    assert outcome.last_cursor == "2026-07-20T06:22:05+00:00"

    hits = await memory.search(tenant="acme", query="widget", caller_principals=None)
    assert any("widget" in h.text.lower() for h in hits)

    # Per-document observability: each file is reported with type/size/chunks.
    assert outcome.documents_reported == 2
    by_id = {d.doc_id: d for d in outcome.documents}
    assert by_id["userguide.pdf"].status == "chunked"
    assert by_id["userguide.pdf"].body_mime == PDF_MIME
    assert by_id["userguide.pdf"].size_bytes > 0
    assert by_id["userguide.pdf"].chunks >= 1
    assert by_id["billing.docx"].status == "chunked"
    assert by_id["billing.docx"].body_mime == DOCX_MIME


async def test_corrupt_pdf_is_skipped_not_fatal() -> None:
    records = [
        _record(
            doc_id="good.pdf",
            mime=PDF_MIME,
            data=_make_pdf(["real content here"]),
            cursor="2026-07-20T06:00:00+00:00",
        ),
        _record(
            doc_id="corrupt.pdf",
            mime=PDF_MIME,
            data=b"%PDF-1.4 but truncated garbage",
            cursor="2026-07-20T06:10:00+00:00",
        ),
    ]
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(_StaticSource(records), spec=_spec(), memory=memory)

    # The corrupt doc is recognised-and-skipped; the good one still ingests and
    # the page cursor still advances past both.
    assert outcome.documents_seen == 1
    assert outcome.documents_skipped == 1
    assert memory.document_count() == 1
    assert outcome.last_cursor == "2026-07-20T06:10:00+00:00"

    # The skip is reported with a human reason (why the file was not chunked).
    by_id = {d.doc_id: d for d in outcome.documents}
    assert by_id["good.pdf"].status == "chunked"
    assert by_id["corrupt.pdf"].status == "skipped"
    assert "extract failed" in (by_id["corrupt.pdf"].reason or "")


async def test_missing_bytes_for_binary_mime_is_skipped() -> None:
    record = _record(
        doc_id="empty.pdf",
        mime=PDF_MIME,
        data=b"",
        cursor="2026-07-20T06:00:00+00:00",
    ).model_copy(update={"body_bytes": None})
    memory = InMemoryEnterpriseMemory()
    outcome = await backfill_workflow(
        _StaticSource([record]), spec=_spec(), memory=memory
    )
    assert outcome.documents_seen == 0
    assert outcome.documents_skipped == 1
    assert memory.document_count() == 0

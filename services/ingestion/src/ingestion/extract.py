"""DOCX / PDF text extraction for the ingestion parse stage.

Binary office/PDF objects arrive as raw *bytes* (a metadata-first connector
base64-ships the object; the connector→ingestion adapter decodes them onto
:attr:`~ingestion.record.IngestedRecord.body_bytes`). This module turns those
bytes into plain text the existing :func:`cf_parse.parse_text` path can chunk —
so a PDF or Word document becomes searchable Enterprise Memory content instead
of being skipped as "binary".

Extraction is deliberately best-effort and *text-only*: we pull the visible
text page-by-page (PDF) / paragraph- and table-cell-wise (DOCX) and join the
pieces with blank lines — the shape ``parse_text`` splits into paragraph
blocks. Layout, images, and embedded objects are dropped; retrieval wants the
words, not the formatting.

Any decode failure is raised as :class:`ExtractionError` so the workflow can
turn it into a *skip* (recognised, not chunked) rather than failing the whole
run — a single corrupt PDF must never sink a terabyte backfill.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable

from ingestion.mime import DOCX_MIME, PDF_MIME

# NOTE: ``pypdf`` and ``python-docx`` are imported lazily inside the extractor
# functions (not at module top-level) on purpose. ``pypdf`` runs
# ``shutil.which`` at import time, which the Temporal *workflow sandbox* forbids
# — and this module is reachable from the workflow definition's import graph.
# Deferring the import keeps workflow validation deterministic while the actual
# extraction runs only inside the activity. (Both are hard deps, always present.)


class ExtractionError(Exception):
    """A supported binary format could not be decoded to text."""


def extract_pdf(data: bytes) -> str:
    """Extract visible text from a PDF, one page per paragraph group."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except (PdfReadError, ValueError, OSError, KeyError) as exc:
        raise ExtractionError(f"could not read PDF: {exc}") from exc
    return _join(list(pages))


def extract_docx(data: bytes) -> str:
    """Extract paragraph + table text from a ``.docx`` Word document."""
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(io.BytesIO(data))
    except (
        PackageNotFoundError,
        zipfile.BadZipFile,
        ValueError,
        OSError,
        KeyError,
    ) as exc:
        raise ExtractionError(f"could not read DOCX: {exc}") from exc

    parts: list[str] = [p.text for p in document.paragraphs]
    # Flatten tables row-by-row so tabular content stays retrievable.
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return _join(parts)


#: MIME → extractor. Mirrors :data:`ingestion.mime._BYTES_MIMES`.
_EXTRACTORS: dict[str, Callable[[bytes], str]] = {
    PDF_MIME: extract_pdf,
    DOCX_MIME: extract_docx,
}


def extract_text(body_mime: str, data: bytes) -> str:
    """Decode ``data`` to plain text using the extractor for ``body_mime``.

    Raises :class:`ExtractionError` for an unsupported MIME, empty bytes, or a
    format-level decode failure.
    """
    extractor = _EXTRACTORS.get(body_mime.lower().strip())
    if extractor is None:
        raise ExtractionError(f"no extractor for MIME {body_mime!r}")
    if not data:
        raise ExtractionError("empty document body")
    return extractor(data)


def _join(parts: list[str]) -> str:
    """Join non-empty, stripped fragments with blank lines (parse_text shape)."""
    return "\n\n".join(text for part in parts if (text := part.strip()))


__all__ = ["ExtractionError", "extract_docx", "extract_pdf", "extract_text"]

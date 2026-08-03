"""Content-type → parser-MIME normalisation for the ingestion pipeline.

A metadata-first connector (e.g. S3) hydrates each object's ``content_type``
from the store, but the store reports the *transport* type (``text/html``,
``application/pdf``, ``image/png``, ``application/octet-stream``, …). The
parser only speaks three MIMEs (html / markdown / plain), so the ingestion
adapter runs each per-record content-type through :func:`normalize_body_mime`
to pick the right parser — and to *flag* a binary/unsupported object as
:data:`BINARY_MIME` so the workflow skips it (0 chunks) instead of feeding the
parser garbage or failing the whole run.

Kept deliberately connector-agnostic: any connector that sets
``IngestionSpec.mime_field`` benefits, not just S3.
"""

from __future__ import annotations

#: Sentinel MIME for content the parser cannot handle (PDF, images, archives,
#: unknown ``application/*`` types). The workflow treats a record with this
#: MIME as "seen but not parsed" — recorded/flagged, never chunked, never an
#: error.
BINARY_MIME = "application/octet-stream"

#: The three text parser-supported MIMEs (mirrors ``workflow._parse_body``).
HTML_MIME = "text/html"
MARKDOWN_MIME = "text/markdown"
TEXT_MIME = "text/plain"

#: Binary document formats the pipeline can *extract* text from (via
#: :mod:`ingestion.extract`). Unlike the text MIMEs these are decoded from raw
#: bytes (``IngestedRecord.body_bytes``), not a UTF-8 string — so a record with
#: one of these MIMEs is parseable but requires the connector to have shipped
#: the object's bytes. See :func:`requires_bytes`.
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_HTML = frozenset({"text/html", "application/xhtml+xml"})
_MARKDOWN = frozenset({"text/markdown", "text/x-markdown"})
# Text-shaped ``application/*`` and ``text/*`` types the plain parser can read.
_TEXT = frozenset(
    {
        "text/plain",
        "text/csv",
        "text/tab-separated-values",
        "text/xml",
        "application/json",
        "application/xml",
        "application/x-yaml",
        "application/yaml",
        "text/yaml",
        "text/x-yaml",
    }
)

# Transport content-types the pipeline can extract text from → canonical
# extractable MIME. Only formats with a working extractor in
# :mod:`ingestion.extract` belong here (``.doc`` / legacy Office is *not*
# handled by python-docx, so it stays binary).
_EXTRACTABLE = {
    "application/pdf": PDF_MIME,
    "application/x-pdf": PDF_MIME,
    DOCX_MIME: DOCX_MIME,
}

#: MIMEs whose body arrives as raw bytes (extracted), not a UTF-8 string.
_BYTES_MIMES = frozenset({PDF_MIME, DOCX_MIME})


def normalize_body_mime(content_type: str | None, *, fallback: str = TEXT_MIME) -> str:
    """Map a transport ``content_type`` to a parser MIME (or :data:`BINARY_MIME`).

    - html-ish → ``text/html``
    - markdown → ``text/markdown``
    - any ``text/*`` or known text-shaped ``application/*`` → ``text/plain``
    - extractable binary (pdf, docx) → :data:`PDF_MIME` / :data:`DOCX_MIME`
    - empty/absent → ``fallback`` (the spec's static ``body_mime``)
    - everything else (images, octet-stream, …) → :data:`BINARY_MIME`
    """
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if not mime:
        return fallback
    if mime in _HTML:
        return HTML_MIME
    if mime in _MARKDOWN:
        return MARKDOWN_MIME
    if mime in _TEXT or mime.startswith("text/"):
        return TEXT_MIME
    if mime in _EXTRACTABLE:
        return _EXTRACTABLE[mime]
    return BINARY_MIME


def is_parseable(body_mime: str) -> bool:
    """True when the workflow can parse this MIME (i.e. not binary/unsupported)."""
    return body_mime.lower().strip() != BINARY_MIME


def requires_bytes(body_mime: str) -> bool:
    """True when this MIME is extracted from raw bytes, not a UTF-8 string.

    The connector→ingestion adapter uses this to decide whether to base64-decode
    the record body into :attr:`~ingestion.record.IngestedRecord.body_bytes`, and
    the workflow uses it to route the record to :mod:`ingestion.extract` instead
    of the text parsers.
    """
    return body_mime.lower().strip() in _BYTES_MIMES

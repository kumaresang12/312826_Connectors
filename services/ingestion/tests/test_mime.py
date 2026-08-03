"""Content-type → parser-MIME normalisation (gap #3)."""

from __future__ import annotations

import pytest
from ingestion.mime import (
    BINARY_MIME,
    DOCX_MIME,
    HTML_MIME,
    MARKDOWN_MIME,
    PDF_MIME,
    TEXT_MIME,
    is_parseable,
    normalize_body_mime,
    requires_bytes,
)


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("text/html", HTML_MIME),
        ("text/html; charset=utf-8", HTML_MIME),
        ("application/xhtml+xml", HTML_MIME),
        ("text/markdown", MARKDOWN_MIME),
        ("text/x-markdown", MARKDOWN_MIME),
        ("text/plain", TEXT_MIME),
        ("TEXT/PLAIN", TEXT_MIME),
        ("application/json", TEXT_MIME),
        ("text/csv", TEXT_MIME),
        ("application/x-yaml", TEXT_MIME),
        ("text/something-new", TEXT_MIME),  # any text/* is readable as plain
        # Extractable binary is now recognised (not skipped).
        ("application/pdf", PDF_MIME),
        ("application/pdf; charset=binary", PDF_MIME),
        ("APPLICATION/PDF", PDF_MIME),
        (DOCX_MIME, DOCX_MIME),
        # Genuinely-unhandled binary stays flagged for skip.
        ("image/png", BINARY_MIME),
        ("application/octet-stream", BINARY_MIME),
        ("application/zip", BINARY_MIME),
        ("application/msword", BINARY_MIME),  # legacy .doc: no extractor
    ],
)
def test_normalize_maps_transport_type_to_parser_mime(
    content_type: str, expected: str
) -> None:
    assert normalize_body_mime(content_type) == expected


def test_requires_bytes_only_for_extractable_binary() -> None:
    assert requires_bytes(PDF_MIME)
    assert requires_bytes(DOCX_MIME)
    assert requires_bytes("APPLICATION/PDF")
    assert not requires_bytes(HTML_MIME)
    assert not requires_bytes(TEXT_MIME)
    assert not requires_bytes(BINARY_MIME)


@pytest.mark.parametrize("empty", ["", None, "   ", ";charset=utf-8"])
def test_empty_or_missing_content_type_falls_back(empty: str | None) -> None:
    assert normalize_body_mime(empty, fallback="text/html") == "text/html"
    # Default fallback is text/plain.
    assert normalize_body_mime(empty) == TEXT_MIME


def test_is_parseable_flags_only_binary() -> None:
    assert is_parseable(HTML_MIME)
    assert is_parseable(MARKDOWN_MIME)
    assert is_parseable(TEXT_MIME)
    # Extractable binary is parseable (extracted, then chunked).
    assert is_parseable(PDF_MIME)
    assert is_parseable(DOCX_MIME)
    assert not is_parseable(BINARY_MIME)
    assert not is_parseable("APPLICATION/OCTET-STREAM")

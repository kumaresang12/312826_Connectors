"""Phase 13 ingestion primitives.

Public surface:

* :mod:`cf_parse.blocks` -- block model with layout metadata.
* :mod:`cf_parse.html` -- HTML -> blocks.
* :mod:`cf_parse.text` -- Markdown / plain-text -> blocks.
* :mod:`cf_parse.chunker` -- token-budget chunker (default 384/64).

The library is deliberately wire-free: everything imported from
``cf_parse`` is pure Python + pydantic + cf-core. Heavyweight parsers
(docx, pdf) will land later as sidecars behind extras.
"""

from __future__ import annotations

from cf_parse.blocks import (
    Block,
    BlockKind,
    Code,
    Heading,
    List,
    Paragraph,
    Table,
)
from cf_parse.chunker import Chunk, ChunkerConfig, chunk_blocks
from cf_parse.classify import SensitivityConfig, SensitivityVerdict, classify
from cf_parse.html import parse_html
from cf_parse.text import parse_markdown, parse_text

__all__ = [
    "Block",
    "BlockKind",
    "Chunk",
    "ChunkerConfig",
    "Code",
    "Heading",
    "List",
    "Paragraph",
    "SensitivityConfig",
    "SensitivityVerdict",
    "Table",
    "chunk_blocks",
    "classify",
    "parse_html",
    "parse_markdown",
    "parse_text",
]

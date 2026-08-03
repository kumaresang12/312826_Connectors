"""Layout-aware block model shared by every parser in :mod:`cf_parse`.

The chunker consumes a flat ``list[Block]``. Each block carries enough
layout metadata for the chunker to keep a chunk from crossing a
heading boundary and for the citation writer to reconstruct
``section_path`` in the query response.

Design notes
------------
* Blocks are pydantic models so the ingestion service can serialise
  them to the Temporal activity boundary without a bespoke codec.
* ``kind`` is redundant with the class name, but keeping it explicit
  lets JSON round-trips through the workflow discriminate the union
  without introspecting Python types.
* ``order`` is a monotonically increasing integer within a document.
  The chunker relies on it, not on list index, so downstream stages
  can filter blocks (e.g. drop nav) without breaking chunk boundaries.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class BlockKind(StrEnum):
    """Discriminator for the :class:`Block` union."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST = "list"
    TABLE = "table"
    CODE = "code"


class _BlockBase(BaseModel):
    """Shared fields for every block type."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: BlockKind
    order: int = Field(
        ...,
        ge=0,
        description="Document-order index; the chunker preserves this.",
    )
    section_path: tuple[str, ...] = Field(
        default=(),
        description=(
            "Heading breadcrumb leading to this block, e.g. "
            "``('KB', 'Getting Started', 'Auth')``. The HTML parser "
            "maintains this as it walks the document."
        ),
    )
    source_url: str | None = Field(
        default=None,
        description="Original document URL; propagated to every Chunk.",
    )


class Heading(_BlockBase):
    kind: BlockKind = BlockKind.HEADING
    level: int = Field(..., ge=1, le=6)
    text: str


class Paragraph(_BlockBase):
    kind: BlockKind = BlockKind.PARAGRAPH
    text: str


class List(_BlockBase):
    """Ordered or unordered list. Items are rendered joined by newlines."""

    kind: BlockKind = BlockKind.LIST
    ordered: bool = False
    items: tuple[str, ...]


class Table(_BlockBase):
    """A simple table. Cells are pre-serialised strings."""

    kind: BlockKind = BlockKind.TABLE
    header: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()


class Code(_BlockBase):
    kind: BlockKind = BlockKind.CODE
    language: str | None = None
    text: str


# The union callers depend on. Discrimination is by ``kind`` so JSON
# transports (Temporal, Kafka) round-trip without a bespoke codec.
Block = Heading | Paragraph | List | Table | Code


def block_text(block: Block) -> str:
    """Render *block* to its canonical string form for chunking.

    Kept as a free function so the chunker never has to ``isinstance``
    against the union in more than one place.
    """

    if isinstance(block, Heading):
        return block.text
    if isinstance(block, Paragraph):
        return block.text
    if isinstance(block, List):
        bullet = "- "
        return "\n".join(f"{bullet}{item}" for item in block.items)
    if isinstance(block, Table):
        lines: list[str] = []
        if block.header:
            lines.append(" | ".join(block.header))
        lines.extend(" | ".join(row) for row in block.rows)
        return "\n".join(lines)
    if isinstance(block, Code):
        return block.text
    # Exhaustive by construction; keep mypy honest.
    raise TypeError(f"unknown block kind: {type(block).__name__}")


__all__ = [
    "Block",
    "BlockKind",
    "Code",
    "Heading",
    "List",
    "Paragraph",
    "Table",
    "block_text",
]

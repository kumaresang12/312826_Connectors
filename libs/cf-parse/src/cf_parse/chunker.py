"""Layout-aware token-budget chunker.

Contract
--------
Given a flat ``list[Block]``, produce a ``list[Chunk]`` where every
chunk:

1. Contains at most ``chunk_tokens`` tokens (default **384**).
2. Overlaps with the previous chunk by at most ``chunk_overlap``
   tokens (default **64**).
3. Never crosses a heading boundary at level <=
   ``respect_heading_level`` (default 3) -- so H1/H2/H3 splits are
   guaranteed section-clean, but H4/H5/H6 do not force a new chunk if
   the section is small.
4. Carries the enclosing ``section_path`` and ``source_url`` on every
   emitted chunk.

Token model
-----------
Tokens are approximated as whitespace-split words. This is *good
enough* for the 384/64 default -- real tokeniser fidelity can be dialed
in per-connector by passing ``tokenizer=some_fn`` when the ingestion
service wants a specific model's tokens. Keeping the default free of
external tokenisers means ``import cf_parse`` costs nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from pydantic import BaseModel, ConfigDict, Field

from cf_parse.blocks import Block, Heading, block_text

Tokenizer = Callable[[str], list[str]]


def _default_tokenizer(text: str) -> list[str]:
    """Whitespace tokeniser -- a reasonable proxy for BPE token counts."""

    return text.split()


class ChunkerConfig(BaseModel):
    """Per-source chunker overrides declared in the manifest ``ingestion`` block.

    ``chunk_tokens`` / ``chunk_overlap`` map directly onto manifest
    fields of the same name. ``respect_heading_level`` is not
    manifest-configurable today; it keeps a sensible default and can
    be lifted into the manifest schema when a caller actually needs
    it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_tokens: int = Field(default=384, ge=1)
    chunk_overlap: int = Field(default=64, ge=0)
    respect_heading_level: int = Field(default=3, ge=1, le=6)

    def __init__(self, **data: object) -> None:
        super().__init__(**data)
        if self.chunk_overlap >= self.chunk_tokens:
            raise ValueError(
                "chunk_overlap must be strictly less than chunk_tokens; "
                f"got overlap={self.chunk_overlap} tokens={self.chunk_tokens}"
            )


class Chunk(BaseModel):
    """A contiguous slice of tokens rendered for embedding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    tokens: int = Field(..., ge=0)
    section_path: tuple[str, ...] = ()
    source_url: str | None = None
    # ``order`` is the position of this chunk within the document --
    # used by the citation writer to reconstruct read order and by
    # deduplication logic in the ingestion service.
    order: int = Field(..., ge=0)


def _section_key(block: Block, respect_level: int) -> tuple[str, ...]:
    """Return the section-path prefix at which chunks must split.

    A chunk is not allowed to straddle two blocks whose section keys
    differ. Headings themselves contribute their own text to the key
    of the block that *follows* them, because their ``section_path``
    is the ancestor path (see ``cf_parse.html``).
    """

    if isinstance(block, Heading) and block.level <= respect_level:
        return (*block.section_path, block.text)
    return tuple(block.section_path[:respect_level])


def chunk_blocks(
    blocks: Sequence[Block],
    *,
    config: ChunkerConfig | None = None,
    tokenizer: Tokenizer | None = None,
) -> list[Chunk]:
    """Pack *blocks* into overlapping token-budget chunks.

    The algorithm is a two-phase pack:

    1. **Section pass**: emit token streams grouped by section key so
       chunks never straddle a respected heading.
    2. **Token pass**: within each section, greedy-fill up to
       ``chunk_tokens``; when a chunk is closed, seed the next chunk
       with the last ``chunk_overlap`` tokens so retrieval near a
       chunk boundary stays coherent.
    """

    cfg = config or ChunkerConfig()
    tokenize = tokenizer or _default_tokenizer

    # Group blocks by their section key.
    sections: list[tuple[tuple[str, ...], list[Block]]] = []
    current_key: tuple[str, ...] | None = None
    current_blocks: list[Block] = []
    for block in blocks:
        key = _section_key(block, cfg.respect_heading_level)
        if current_key is None or key != current_key:
            if current_blocks:
                sections.append((cast(tuple[str, ...], current_key), current_blocks))
            current_key = key
            current_blocks = [block]
        else:
            current_blocks.append(block)
    if current_blocks:
        sections.append((cast(tuple[str, ...], current_key), current_blocks))

    chunks: list[Chunk] = []
    order = 0
    for section_key, section_blocks in sections:
        # Choose the section path + source_url from the first
        # non-heading block; fall back to the heading's own path.
        source_url: str | None = None
        for b in section_blocks:
            if b.source_url:
                source_url = b.source_url
                break
        section_path = section_key

        # Tokenise per block, then flatten so the greedy packer can
        # respect the ``chunk_tokens`` budget precisely.
        tokens: list[str] = []
        for block in section_blocks:
            text = block_text(block)
            if not text:
                continue
            # Blank line between blocks so downstream text is readable.
            if tokens:
                tokens.append("\n")
            tokens.extend(tokenize(text))

        # Drop the sentinel newlines from the token count -- they're
        # rendering glue, not model tokens.
        def _real(tok: str) -> bool:
            return tok != "\n"

        i = 0
        while i < len(tokens):
            budget = cfg.chunk_tokens
            j = i
            real_count = 0
            while j < len(tokens) and real_count < budget:
                if _real(tokens[j]):
                    real_count += 1
                j += 1
            chunk_tokens = tokens[i:j]
            text = " ".join(t for t in chunk_tokens if _real(t)).strip()
            # Render newlines back where they sat, so paragraph breaks
            # survive into the embedded chunk.
            rendered: list[str] = []
            for tok in chunk_tokens:
                if tok == "\n":
                    rendered.append("\n")
                else:
                    if rendered and not rendered[-1].endswith("\n"):
                        rendered.append(" ")
                    rendered.append(tok)
            rendered_text = "".join(rendered).strip()
            if rendered_text:
                chunks.append(
                    Chunk(
                        text=rendered_text,
                        tokens=real_count,
                        section_path=section_path,
                        source_url=source_url,
                        order=order,
                    )
                )
                order += 1
            if j >= len(tokens):
                break
            # Slide window forward, keeping ``chunk_overlap`` real tokens.
            if cfg.chunk_overlap == 0:
                i = j
                continue
            # Walk back from ``j`` until we've retained ``chunk_overlap``
            # real tokens; that's the new ``i``.
            back = j
            kept = 0
            while back > i and kept < cfg.chunk_overlap:
                back -= 1
                if _real(tokens[back]):
                    kept += 1
            # Guarantee forward progress.
            i = max(back, i + 1)

    return chunks


__all__ = ["Chunk", "ChunkerConfig", "Tokenizer", "chunk_blocks"]
